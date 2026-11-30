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

    def test_five_cycle_failed_turn_attribution_window(self):
        import ccc_herdr_production187 as prod187

        win = collections.deque(maxlen=5)
        rows = [
            {'control_coverage': {'input_enrolled': True, 'current_reader_bound': True, 'current_selection_verified': True},
             'submit_phase': 'native_received', 'native_turn_kind': 'error'},
            {'control_coverage': {'input_enrolled': True, 'current_reader_bound': True, 'current_selection_verified': True},
             'recovery_reason': 'provider_retry_backoff_active', 'native_turn_kind': 'error'},
            {'control_coverage': {'input_enrolled': True, 'current_reader_bound': True, 'current_selection_verified': True},
             'recovery_reason': 'user_draft_preserved', 'native_turn_kind': 'error'},
            {'control_coverage': {'input_enrolled': True, 'current_reader_bound': False, 'current_selection_verified': False},
             'recovery_reason': 'current_native_thread_unbound', 'native_turn_kind': 'error'},
        ]
        for i in range(6):
            summary = prod187.summarize_failed_turn_attribution(rows, win, 1.5 + i * 0.1)
        self.assertEqual(summary['window_cycles'], 5)
        self.assertEqual(len(summary['recent_five_elapsed_seconds']), 5)
        self.assertEqual(summary['current_cycle'], {
            'eligible_failed_turns': 4,
            'received': 1,
            'backing_off': 1,
            'draft_blocked': 1,
            'identity_unknown': 1,
            'other_blocked': 0,
        })
        self.assertEqual(summary['five_cycle_totals']['eligible_failed_turns'], 20)
        self.assertEqual(summary['five_cycle_totals']['received'], 5)
        self.assertEqual(summary['five_cycle_totals']['draft_blocked'], 5)


if __name__ == '__main__':
    unittest.main()
