"""Offline continuity across AGY log rotation, process replacement and both hosts."""
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location('agy_base', Path(__file__).with_name('test_herdr_agy.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class Continuity(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.Agy524()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.m = f.m
        self.start = 1768046400
        timer = patch.object(f.m.time, 'time', return_value=self.start)
        self.clock = timer.start()
        self.addCleanup(timer.stop)
        self.path = f.home / self.m.LEDGER
        self.original = f.log
        self.assertEqual(f.tick(), 'submitted')
        self.clock.return_value += 90
        self.old, = self.attempts()
        self.f.g.scope = SimpleNamespace(birth=lambda pid: f.proc['birth'] if pid == f.proc['pid'] else None)
        probe = patch('ccc_request_recovery.process_absent', return_value=True)
        self.exited = probe.start()
        self.addCleanup(probe.stop)

    def attempts(self):
        return list(self.m.load(self.path)['attempts'].values())

    def rotate(self, pid=934):
        f = self.f
        f.proc.update(pid=pid, birth=[201, 42])
        f.terminal['foreground_pgid'] = pid
        f.files.pop(f.log)
        f.log = f.log.with_name('cli-20260110_121010.log')
        f.log.write_text('telemetry\n')
        st = f.log.stat()
        f.files[f.log] = dict(device=st.st_dev, inode=st.st_ino)

    def append(self, n, when, msg='new manual turn', model=False):
        f = self.f
        stamp = datetime.fromtimestamp(self.start + when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        if model:
            row = dict(type='GENERIC', source='MODEL', content='answer')
        else:
            row = dict(type='USER_INPUT', source='USER_EXPLICIT', content=f'<USER_REQUEST>\n{msg}\n</USER_REQUEST>')
            clock = datetime.fromtimestamp(self.start + when).strftime('%m%d %H:%M:%S.%f')
            with f.log.open('a') as stream:
                stream.write(f.submit.replace('0101 12:00:00.010000', clock))
        with f.transcript.open('a') as stream:
            stream.write(json.dumps(dict(row, step_index=n, status='DONE', created_at=stamp)) + '\n')

    def append_failure(self, step=12):
        f = self.f
        clock = datetime.fromtimestamp(self.start+55).strftime('%m%d %H:%M:%S.%f')
        with f.log.open('a') as stream:
            stream.write(f'E{clock}  100 errorreport.go:282] {f.error}\n')
        f.frame = f.frame.replace(f.tid + '-10', f.tid + '-' + str(step))

    def held(self):
        self.assertEqual(self.f.tick(), 'pending_no_replay')
        self.assertEqual(self.attempts(), [self.old])
        self.assertEqual(len(self.f.sends), 1)

    def test_original_log_receipt_after_relaunch_no_replay(self):
        self.f.confirm()
        self.f._grow_transcript()
        self.rotate()
        self.assertEqual(self.f.tick(), 'native_received')
        a, = self.attempts()
        self.assertFalse(a['sender_proven'])
        self.assertEqual(a['native'], self.old['native'])
        self.assertEqual(a['processes'], self.old['processes'])
        self.assertEqual(len(self.f.sends), 1)

    def test_new_log_same_text_is_not_a_receipt(self):
        self.rotate()
        self.f.confirm()
        self.held()

    def test_predecessor_must_have_exited(self):
        self.f.confirm()
        self.rotate()
        self.exited.return_value = False
        self.held()

    def test_no_credit_for_replaced_or_ambiguous_log(self):
        self.f.confirm()
        self.rotate()
        other = self.original.with_name('cli-2000.log')
        other.hardlink_to(self.original)
        self.held()
        other.unlink()
        old = self.original.rename(self.original.with_suffix('.prev'))
        self.original.write_bytes(old.read_bytes())
        self.held()

    def test_missing_log_independent_user_and_model(self):
        self.rotate()
        self.original.unlink()
        self.append(11, 15)
        self.held()
        self.append(12, 17, model=True)
        self.assertEqual(self.f.tick(), 'native_observed')
        a, = self.attempts()
        self.assertEqual(a['resolution'], 'superseded')
        self.assertFalse(a['sender_proven'])
        self.assertEqual(len(self.f.sends), 1)

    def test_new_error_needs_full_native_evidence_then_idle_cycle(self):
        f = self.f
        self.rotate()
        self.append(11, 15)
        self.held()
        self.append_failure()
        frame = f.frame
        for wrong in (frame.replace(f.tid + '-12', f.tid + '-13'), frame.replace('>', '> draft'),
                      frame.replace('524', '503'), frame.replace(f.tid, f.sid)):
            f.frame = wrong
            self.held()
        f.frame = frame
        snapshot = dict(panel_inventory=[f.row, f.row])
        self.m.step(f.g, snapshot, f.home, f.w)
        self.assertEqual(snapshot['agy_524']['panels'][0]['status'], 'native_observed')
        self.assertEqual(self.attempts()[0]['resolution'], 'superseded')
        self.assertEqual(len(f.sends), 1)
        self.assertEqual(f.tick(), 'submitted')
        self.assertEqual(f.tick(), 'pending_no_replay')
        self.assertEqual(len(f.sends), 2)

    def test_cross_host_cmux_receipt_never_submits(self):
        f = self.f
        f.confirm()
        self.rotate()
        item = dict(workspace_id='b', surface_id='other', pid=f.proc['pid'])
        ledger = self.m.load(self.path)
        with patch.object(self.m, '_cmux_run', side_effect=AssertionError('input path')):
            result = self.m._cmux_panel(f.g, '/fixture', item, f.policy, f.w, ledger, lambda: None, set())
        self.assertEqual(result, 'native_received')
        self.assertEqual(len(f.sends), 1)

    def test_reused_sid_other_transcript_is_held(self):
        self.rotate()
        self.append(11, 15)
        self.append(12, 16, model=True)
        old = self.f.transcript.rename(self.f.transcript.with_suffix('.prev'))
        self.f.transcript.write_bytes(old.read_bytes())
        self.held()

    def test_new_user_error_not_the_same_submit_or_a_veto(self):
        self.append(11, 15)
        self.append_failure()
        log = self.f.log.read_text()
        for wrong in (log.replace(self.f.tid, self.f.sid), log.replace('status:OK', 'status:FAILED'),
                      log + 'E0101 12:00:01.123456   100 errorreport.go:1] other error\n'):
            self.f.log.write_text(wrong)
            self.held()
        self.f.log.write_text(log)
        self.assertEqual(self.f.tick(), 'native_observed')
        self.assertEqual(len(self.f.sends), 1)

    def test_later_independent_turn_after_ambiguous_input(self):
        self.rotate()
        self.append(11, 1, msg=self.m.PROMPT)
        self.append(12, 3, model=True)
        self.held()
        self.append(13, 15)
        self.append(14, 19, model=True)
        self.assertEqual(self.f.tick(), 'native_observed')
        self.assertEqual(len(self.f.sends), 1)

    def test_changed_anchor_or_gap_or_wrong_trajectory_blocks(self):
        self.rotate()
        self.append(11, 15)
        self.append(12, 16, model=True)
        f = self.f
        before = f.transcript.read_text()
        for bad in (before.replace('USER_INPUT', 'UNKNOWN', 1), before.replace('index": 11', 'index": 12'),
                    before.replace('"DONE"', '"RUNNING"')):
            f.transcript.write_text(bad)
            self.held()
        f.transcript.write_text(before)
        f.log.write_text(f.log.read_text().replace(f.tid, f.sid))
        self.held()


    def test_rejected_repair_cannot_be_overridden_by_normal_cycle(self):
        f = self.f
        f.confirm()
        self.rotate()
        key = self.m.event_key(self.old)
        f.g.guard_config['agy_receipt_repair'] = {key: dict(attempt_sha256='0'*64, log=self.original.name)}
        with patch.object(self.m, '_normal_cycle') as normal:
            f.tick()
            normal.assert_not_called()
        self.held()
        self.held()
        del f.g.guard_config['agy_receipt_repair']
        self.assertEqual(f.tick(), 'native_received')
        self.assertEqual(len(f.sends), 1)
