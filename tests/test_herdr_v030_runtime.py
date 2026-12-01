import collections
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
GUARD_DIR = ROOT / 'integrations' / 'herdr' / 'guard'
RT_DIR = ROOT / 'integrations' / 'herdr' / 'runtime'


class HerdrV030RuntimeTests(unittest.TestCase):
    def setUp(self):
        self._orig_path = list(sys.path)
        self._orig_modules = dict(sys.modules)
        for name in list(sys.modules):
            if name.startswith('ccc_'):
                sys.modules.pop(name, None)
        for p in (str(ROOT), str(RT_DIR), str(GUARD_DIR)):
            if p not in sys.path:
                sys.path.insert(0, p)

    def tearDown(self):
        sys.path[:] = self._orig_path
        for name in list(sys.modules):
            if name not in self._orig_modules:
                sys.modules.pop(name, None)
        sys.modules.update(self._orig_modules)

    def test_open_goal_turn_accepts_user_message_kind(self):
        import ccc_codex_goal as codex_goal

        target = {'workspace_id': 'ws-1', 'surface_id': 'sf-1'}
        turn = {
            'kind': 'user_message',
            'session_id': '019a0000-0000-7000-8000-000000000101',
            'pid': 4242,
            'process_start': 1700000000,
            'birth': [1700000000, 123],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            locks = root / 'thread-writer-locks'
            locks.mkdir()
            lock_file = locks / (turn['session_id'] + '.lock')
            lock_file.write_text('lock')
            state_db = root / 'state_5.sqlite'
            state_db.write_bytes(b'sqlite-placeholder')
            st_lock = lock_file.stat()
            st_db = state_db.stat()
            fake_files = {
                lock_file: {'device': st_lock.st_dev, 'inode': st_lock.st_ino},
                state_db: {'device': st_db.st_dev, 'inode': st_db.st_ino},
            }
            fake_proc = {
                'surface_id': 'sf-1',
                'environment_workspace_id': 'ws-1',
                'birth': [1700000000, 123],
            }
            with mock.patch.object(codex_goal, 'standalone_turn_valid', return_value=True), \
                 mock.patch.object(codex_goal.scope, 'process', return_value=fake_proc), \
                 mock.patch.object(codex_goal, 'writer_files', return_value=fake_files), \
                 mock.patch.object(codex_goal, '_db_root_or_none', return_value=root), \
                 mock.patch.object(codex_goal, '_root_pin', return_value=('pin',)):
                res = codex_goal.goal_state_for_open_turn(target, turn)
        self.assertEqual(res['status'], 'absent')
        self.assertEqual(res['session_id'], turn['session_id'])

    def test_exit_context_index_accepts_apfs_reboot_st_dev_shift_with_same_inodes(self):
        import ccc_herdr_exit_context as exit_ctx

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            state.chmod(0o700)
            ctx_dir = state / 'original-exit-contexts'
            ctx_dir.mkdir(mode=0o700)
            st_info = state.lstat()
            dir_info = ctx_dir.lstat()
            old_dev = st_info.st_dev + 3
            idx_payload = {
                'schema': 'ccc-exit-context-index-v2',
                'entries': {},
                'directory_identity': [old_dev, dir_info.st_ino],
                'state_identity': [old_dev, st_info.st_ino],
            }
            idx_file = ctx_dir / 'index.json'
            idx_file.write_bytes(exit_ctx.canonical(idx_payload) + b'\n')
            idx_file.chmod(0o600)
            provenance = {
                'original_stores': {
                    'state': str(state),
                    'state_identity': [st_info.st_dev, st_info.st_ino],
                }
            }
            guard = mock.Mock()
            guard.guard_config = {
                'original_exit_capture': {'enabled': True},
                'original_stores': provenance['original_stores'],
            }
            monitor = exit_ctx.ExitContextMonitor(state, clock=lambda: 100.0, provenance=provenance)
            out = monitor.tick(guard, mock.Mock(), {'agents': []}, state, owner_recheck=lambda: None)
            self.assertEqual(out['phase'], 'observed')
            self.assertEqual(out['errors'], [])

            bad_payload = dict(idx_payload, directory_identity=[old_dev, dir_info.st_ino + 999])
            idx_file.write_bytes(exit_ctx.canonical(bad_payload) + b'\n')
            idx_file.chmod(0o600)
            monitor2 = exit_ctx.ExitContextMonitor(state, clock=lambda: 100.0, provenance=provenance)
            out2 = monitor2.tick(guard, mock.Mock(), {'agents': []}, state, owner_recheck=lambda: None)
            self.assertEqual(out2['phase'], 'attention')
            self.assertTrue(any('invalid_context_index_or_directory' in e for e in out2['errors']))

    def test_host_registry_retires_exited_prior_owner_claims_across_reboot(self):
        import ccc_herdr_exit_context as exit_ctx
        import ccc_original_host_registration as host_reg

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            state.chmod(0o700)
            hosts_dir = state / 'original-child-hosts'
            hosts_dir.mkdir(mode=0o700)
            st_info = state.lstat()
            old_dev = st_info.st_dev + 3

            dead_identity = {
                'owner': {'pid': 111, 'birth': [1000, 1], 'service_release': '/old'},
                'host_pid': 22222,
                'host_birth': [1001, 2],
                'terminal': {'tty': '/dev/ttys099', 'pgid': 22222},
            }
            dead_name = hashlib.sha256(exit_ctx.canonical(dead_identity)).hexdigest() + '.json'
            dead_claim = {
                'schema': host_reg.SCHEMA,
                'binding': {'cmux_surface_id': 'surface-demo-1'},
                'host_identity': dead_identity,
                'host_directory': str(state),
                'directory_identity': [old_dev, st_info.st_ino],
                'original_state_identity': [old_dev, st_info.st_ino],
            }
            dead_file = hosts_dir / dead_name
            dead_file.write_bytes(exit_ctx.canonical(dead_claim) + b'\n')
            dead_file.chmod(0o600)

            live_foreign_identity = dict(dead_identity, host_pid=33333, host_birth=[2002, 3])
            live_name = hashlib.sha256(exit_ctx.canonical(live_foreign_identity)).hexdigest() + '.json'
            live_claim = dict(dead_claim, host_identity=live_foreign_identity)
            live_file = hosts_dir / live_name
            live_file.write_bytes(exit_ctx.canonical(live_claim) + b'\n')
            live_file.chmod(0o600)

            guard = mock.Mock()
            guard.guard_config = {
                'original_stores': {
                    'state': str(state),
                    'state_identity': [st_info.st_dev, st_info.st_ino],
                }
            }
            guard.scope.birth.side_effect = lambda pid: [2002, 3] if pid == 33333 else None

            reg = host_reg.OriginalHostRegistry(
                state, state,
                owner_identity={'pid': 999, 'birth': [3000, 1], 'service_release': '/new'},
                owner_recheck=lambda: None,
                entry_prefix=['/usr/bin/python3'],
            )
            registrations, held = reg.collect(guard, {'panel_inventory': []})
            self.assertEqual(registrations, [])
            self.assertEqual(len(held), 1)
            self.assertEqual(held[0]['claim'], live_name)
            self.assertIn('original_host_claim_owner_changed', held[0]['reason'])

    def test_capture_records_only_enrolled_retryable_failed_turns(self):
        import ccc_herdr_codex as codex
        import ccc_herdr_guard as transport
        import ccc_herdr_native_query as native_query

        failed = {'message': 'stream disconnected before completion'}
        # pane -> (native turn kind, native_admission result, turn error, enrolled)
        panes = {
            'p1': ('task_complete', (True, None, 'stream'), failed, True),
            'p2': ('native_activity', (False, 'native_failed_turn_unverified', None), None, True),
            'p3': ('task_complete', (True, 'native_codex_active_goal_unfinished', None), None, True),
            'p4': ('task_complete', (False, 'native_blocked_goal_selection_unverified', 'stream'), failed, True),
            'p5': ('task_complete', (False, 'native_terminal_not_retryable', 'bad_request'), failed, True),
            'p6': ('unknown', None, None, True),
            'p7': ('task_complete', (True, None, 'stream'), failed, False),
            'p8': ('task_complete', (False, 'native_goal_paused', 'stream'), failed, True),
        }

        class Base:
            def capture(self, state):
                return {'agents': [{'agent': 'codex', 'process_bound': True, 'session': pane,
                                    'pane_id': pane, 'pid': 500, 'key': 'sock#' + pane}
                                   for pane in panes], 'active_rules': {}}

        guard = object.__new__(codex.build_guard_class(Base))
        guard.guard_config = {'ccc_config': '/unused/config.json', 'armed': True}
        guard.config = {}
        guard.screens = {}
        guard.process = lambda pid: {'pid': pid, 'birth': [1, 2]}
        guard.codex_sources = {('sock', pane): {'turn': {'kind': kind, 'session_id': 'sid-' + pane,
                                                        'turn_id': 'tid-' + pane, 'error': error},
                                                'goal': {'status': 'absent'}}
                               for pane, (kind, _, error, _) in panes.items()}

        def policy(config, endpoint):
            enabled = panes[endpoint['session']][3]
            return enabled, None if enabled else 'panel_not_enrolled'

        def native_admission(endpoint, process, turn, goal, request_attempts=None):
            return panes[endpoint['session']][1]

        with mock.patch.object(transport, 'observed_config', return_value={'mode': 'armed'}), \
             mock.patch.object(transport, 'endpoint_for',
                               side_effect=lambda config, session: {'socket': 'sock', 'session': session}), \
             mock.patch.object(codex, 'policy', side_effect=policy), \
             mock.patch.object(codex, 'request_attempts', return_value={}), \
             mock.patch.object(codex, 'native_admission', side_effect=native_admission), \
             mock.patch.object(codex, 'screen_admission', return_value=(True, None)), \
             mock.patch.object(codex, 'compact_observation', return_value={}), \
             mock.patch.object(codex, 'reader_observation', return_value={}), \
             mock.patch.object(codex, 'selection_observation', return_value={}), \
             mock.patch.object(codex, 'panel_control_coverage', return_value={}), \
             mock.patch.object(codex, 'fleet_control_coverage', return_value={}), \
             mock.patch.object(native_query, 'observe_ingress', return_value={}), \
             mock.patch.object(native_query, 'fleet_ingress_health', return_value={}):
            result = guard._capture_codex(Path('/unused'))
        self.assertEqual([row['continuation_eligible'] for row in result['agents']],
                         [True, False, True, False, False, False, False, False])
        self.assertEqual(guard.codex_failed_turns, {
            'sock#p1': {'session_id': 'sid-p1', 'turn_id': 'tid-p1', 'error_kind': 'stream'},
            'sock#p4': {'session_id': 'sid-p4', 'turn_id': 'tid-p4', 'error_kind': 'stream'}})

    def test_failed_turn_denominator_follows_each_turn_for_five_rounds(self):
        import ccc_herdr_codex as codex
        from types import SimpleNamespace

        def row(pane, reason, phase='none', enrolled=True):
            return {'agent': 'codex', 'key': 'sock#' + pane, 'session': 'test', 'pane_id': pane,
                    'auto_input_enabled': enrolled, 'recovery_reason': reason, 'submit_phase': phase}

        def attempt(pane, phase):
            return {'key': 'sock#' + pane, 'phase': phase,
                    'source': {'turn': {'session_id': 'sid-' + pane, 'turn_id': 'tid-' + pane}}}

        failed = {'sock#' + pane: {'session_id': 'sid-' + pane, 'turn_id': 'tid-' + pane,
                                   'error_kind': 'stream'} for pane in ('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7')}
        guard = SimpleNamespace(codex_failed_turns=failed)
        rows = [row('p1', 'original_codex_continue_submission', 'submitted'),
                row('p2', 'user_draft_preserved'),
                row('p3', 'provider_retry_server_floor', 'prewrite_refused'),
                row('p4', 'native_blocked_goal_selection_unverified'),
                row('p5', 'Original inner terminal changed'),
                row('p6', 'provider_retry_failure_reserved'),
                row('p7', 'discovered_endpoint_monitor_only', enrolled=False),
                row('p8', 'native_failed_turn_unverified')]
        attempts = {'a1': attempt('p1', 'submitted'), 'a3': attempt('p3', 'prewrite_refused')}
        first = codex.failed_turn_attribution(guard, {'agents': rows}, attempts)
        self.assertEqual((first['failed_turns'], first['current_failed_turns'], first['received'],
                          first['input_pending'], first['draft_blocked'], first['backing_off'],
                          first['identity_unknown'], first['unattributed']), (6, 6, 0, 1, 1, 1, 2, 1))
        self.assertEqual(sum(first[k] for k in codex.FAILED_TURN_OUTCOMES), first['failed_turns'])
        self.assertEqual(first['input_operations'], 0)

        # The continued turn ends; its panel now works on a new turn.
        attempts['a1']['phase'] = 'native_received'
        guard.codex_failed_turns = {k: v for k, v in failed.items() if k != 'sock#p1'}
        rows[0] = row('p1', 'native_failed_turn_unverified')
        second = codex.failed_turn_attribution(guard, {'agents': rows}, attempts)
        self.assertEqual((second['failed_turns'], second['current_failed_turns'], second['received'],
                          second['input_pending']), (6, 5, 1, 0))
        self.assertNotIn('tid-p1', [entry['turn_id'] for entry in second['unreceived']])

        # Each turn leaves the window five rounds after it was last current.
        guard.codex_failed_turns = {}
        for _ in range(3):
            held = codex.failed_turn_attribution(guard, {'agents': rows}, attempts)
        self.assertEqual((held['failed_turns'], held['current_failed_turns'], held['received'],
                          held['rounds_observed']), (6, 0, 1, 5))
        p1_expired = codex.failed_turn_attribution(guard, {'agents': rows}, attempts)
        self.assertEqual((p1_expired['failed_turns'], p1_expired['received']), (5, 0))
        expired = codex.failed_turn_attribution(guard, {'agents': rows}, attempts)
        self.assertEqual(expired['failed_turns'], 0)

    def test_step_publishes_attribution_from_original_ledger(self):
        import ccc_herdr_codex as codex
        from types import SimpleNamespace

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            row = {'agent': 'codex', 'key': 'sock#p1', 'session': 'test', 'pane_id': 'p1',
                   'process_bound': False, 'auto_input_enabled': True,
                   'recovery_reason': 'user_draft_preserved'}
            guard = SimpleNamespace(guard_config={}, codex_failed_turns={
                'sock#p1': {'session_id': 'sid-p1', 'turn_id': 'tid-p1', 'error_kind': 'stream'}})
            snapshot = {'agents': [dict(row)]}
            codex.step(guard, snapshot, state)
            self.assertEqual(snapshot['codex_failed_turn_attribution']['draft_blocked'], 1)
            ledger = {'schema': 'herdr-codex-input-ledger-v176', 'attempts': {'a1': {
                'key': 'sock#p1', 'phase': 'native_received', 'input_operations': 1,
                'source': {'turn': {'session_id': 'sid-p1', 'turn_id': 'tid-p1'}}}}}
            (state / 'herdr-codex-input-ledger.json').write_text(json.dumps(ledger))
            guard.codex_failed_turns = {}
            snapshot = {'agents': [dict(row, recovery_reason='native_failed_turn_unverified')]}
            codex.step(guard, snapshot, state)
            result = snapshot['codex_failed_turn_attribution']
            self.assertEqual((result['failed_turns'], result['received'], result['draft_blocked']), (1, 1, 0))

    def test_production_status_keeps_latency_window_and_turn_counts(self):
        import ccc_herdr_production187 as prod187

        window = collections.deque(maxlen=5)
        for i in range(6):
            snapshot = {'codex_failed_turn_attribution': {'failed_turns': 2, 'received': 1}}
            summary = prod187.summarize_failed_turn_attribution(snapshot, window, 1.5 + i * 0.1)
        self.assertNotIn('codex_failed_turn_attribution', snapshot)
        self.assertEqual(summary['recent_five_elapsed_seconds'], [1.6, 1.7, 1.8, 1.9, 2.0])
        self.assertEqual((summary['failed_turns'], summary['received']), (2, 1))
        held = prod187.summarize_failed_turn_attribution({'mode': 'held'}, window, 9.0)
        self.assertEqual((held['failed_turns'], held['error']), (None, 'codex_step_not_completed'))
        self.assertEqual(held['recent_five_elapsed_seconds'][-1], 9.0)


if __name__ == '__main__':
    unittest.main()
