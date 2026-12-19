"""An acknowledged previous AGY process must never cause a second input."""
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch
import unittest

spec = importlib.util.spec_from_file_location('old_agy_fixture', Path(__file__).with_name('test_herdr_agy.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class Reconcile(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.Agy524('runTest')
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.m = f.m
        self.home = f.home
        self.pin = patch.object(Path, 'home', return_value=f.home)
        self.pin.start()
        self.addCleanup(self.pin.stop)
        root = self.home / 'example/profile/antigravity-cli'
        f.g.guard_config['agy_relay'] = dict(profile=str(root), log=str(f.home/'relay.jsonl'),
                transport_prefix='test: ', route_prefix='route: ', id_separator=' / ')
        root.parent.mkdir(parents=True)
        f.root.rename(root)
        for attr in ['log', 'lock', 'transcript']:
            setattr(f, attr, root / getattr(f, attr).relative_to(f.root))
        f.root = root
        self.card = '--gemini_dir=' + str(root.parent)
        f.argv.insert(1, self.card)
        self.set_files(f.log)
        self.assertEqual(f.tick(), 'submitted')
        f.confirm()
        f._grow_transcript(amount=8192)
        self.ledger = f.home / self.m.LEDGER
        self.key, = self.m.load(self.ledger)['attempts']
        self.previous = self.read()
        self.enroll(self.previous)
        f.proc.update(pid=765, birth=[200,3])
        f.terminal['foreground_pgid'] = 765
        self.new_log = root / 'log/cli-20260101_123000.log'
        self.new_log.write_text(f.submit)
        self.set_files(self.new_log)
        self.before = self.ledger.read_bytes()

    def read(self):
        return self.m.load(self.ledger)['attempts'][self.key]

    def enroll(self, item):
        self.f.g.guard_config['agy_receipt_repair'] = {
            self.key: dict(attempt_sha256=self.m.digest(self.f.w.life.canonical(item)), log=self.f.log.name)}

    def set_files(self, log):
        self.f.files.clear()
        for path in [self.f.lock, log]:
            self.f.files[path] = dict(device=path.stat().st_dev, inode=path.stat().st_ino)

    def held(self, repair=True):
        old = self.ledger.read_bytes()
        if repair:
            self.f.g._agy_receipt_cycle_done = False
            with patch.object(self.m, '_normal_cycle') as normal:
                self.f.tick()
                normal.assert_not_called()
        else:
            self.f.tick()
        self.assertEqual(self.ledger.read_bytes(), old)
        self.assertEqual(len(self.f.sends), 1)

    def test_receipt_only_and_idempotent(self):
        self.assertEqual(self.f.tick(), 'native_received')
        after = self.read()
        self.assertIs(after.pop('sender_proven'), False)
        self.assertGreaterEqual(after.pop('received_at'), self.previous['attempted_at'])
        self.assertEqual(after, dict(self.previous, phase='native_received'))
        self.held(repair=False)

    def test_no_repair_without_config_or_when_digest_changes(self):
        plan = self.f.g.guard_config.pop('agy_receipt_repair')
        self.held(repair=False)
        plan[self.key]['attempt_sha256'] = 'a'*64
        self.f.g.guard_config['agy_receipt_repair'] = plan
        self.held()

    def test_unrelated_and_duplicate_sid_pending(self):
        data = self.m.load(self.ledger)
        other = dict(self.previous, key='other', binding=dict(self.previous['binding'], key='other'),
                     trajectory='12345678-1234-1234-1234-123456789012')
        data['attempts'][self.m.event_key(other)] = other
        self.f.w.atomic(self.ledger, data)
        self.held()

    def test_unconfirmed_input_never_repaired(self):
        for field, value in [('phase','write_unknown'), ('wire_requests',2), ('submit_hash','a'*64),
                             ('failure_hash','b'*64), ('intent_id','b'*32), ('host_response',{'error':{}})]:
            ledger = json.loads(self.before)
            row = ledger['attempts'][self.key]
            row[field] = value
            self.enroll(row)
            self.f.w.atomic(self.ledger, ledger)
            self.held()

    def test_replaced_log_lock_and_transcript(self):
        for path in (self.f.log, self.f.lock, self.f.transcript):
            old = path.rename(path.with_suffix('.old'))
            path.write_bytes(old.read_bytes())
            self.set_files(self.new_log)
            self.held()
            old.replace(path)
            self.set_files(self.new_log)

    def test_old_log_substitution_and_link(self):
        item = self.f.g.guard_config['agy_receipt_repair'][self.key]
        for name in (self.new_log.name, '../log/' + self.f.log.name, str(self.f.log), 'cli-000.log'):
            item['log'] = name
            self.held()
        item['log'] = self.f.log.name
        self.f.log.with_name('cli-000.log').hardlink_to(self.f.log)
        self.held()

    def test_expanded_transcript_and_old_log(self):
        self.f._grow_transcript(step=13)
        with patch.object(self.m, 'LOG_TAIL_LIMIT', 2048):
            self.assertEqual(self.f.tick(), 'native_received')
        self.assertEqual(len(self.f.sends),1)

    def test_wrong_profile_and_rebound_panel(self):
        for args in ([], ['--gemini_dir=/school'], ['--gemini_dir=/home'],
                     [self.card, self.card], [self.card, '--gemini_dir', '/home']):
            self.f.argv[:] = [str(self.f.exe), *args]
            self.held()
        self.f.argv[:] = [str(self.f.exe), self.card]
        self.f.terminal['binding']['terminal_id'] = 'another'
        self.held()

    def test_draft_survey_and_duplicate_panel_cannot_trigger_input(self):
        self.f.frame = self.f.frame.replace('>', '> unsent')
        snap = dict(panel_inventory=[self.f.row, self.f.row])
        with patch.object(self.m, '_step_cmux_agy') as cmux, patch.object(self.m, 'panel') as normal:
            self.m.step(self.f.g, snap, self.home, self.f.w)
            normal.assert_not_called()
            cmux.assert_not_called()
        self.assertEqual(len(self.f.sends),1)
        self.assertEqual(self.read()['phase'], 'submitted')

    def test_repair_cycle_bypasses_all_input_paths(self):
        self.f.frame = self.f.frame.replace('>', '> unsent')
        with patch.object(self.m, '_step_cmux_agy') as cmux, patch.object(self.m, 'panel') as normal:
            self.assertEqual(self.f.tick(), 'native_received')
            normal.assert_not_called()
            cmux.assert_not_called()
        self.assertEqual(len(self.f.sends),1)

    def test_input_body_or_time_changed(self):
        data = self.f.transcript.read_bytes()
        for changed in (data.replace(b'USER_EXPLICIT',b'USER_OTHER'), data.replace(b'created_at',b'missing_at'),
                        data.replace(b'USER_INPUT', b'USER_OTHER', 1)):
            self.f.transcript.write_bytes(changed)
            self.held()

    def test_old_generation_does_not_qualify(self):
        self.f.proc.update(self.previous['processes'][0])
        self.f.terminal['foreground_pgid'] = self.f.proc['pid']
        self.held()

    def test_missing_and_previously_received_do_not_enter_normal_cycle(self):
        g = self.f.g
        self.assertEqual(self.f.tick(), 'native_received')
        saved = self.ledger.read_bytes()
        for expected, key in [('already', self.key), ('missing', 'a'*64)]:
            g._agy_receipt_cycle_done = False
            g.guard_config['agy_receipt_repair'] = {key: {}}
            snap = dict(panel_inventory=[self.f.row])
            with patch.object(self.m, '_normal_cycle') as normal:
                self.m.step(g, snap, self.home, self.f.w)
                normal.assert_not_called()
            report = snap['agy_524']['repair_only']
            self.assertEqual(report[expected], 1)
            self.assertEqual(report['new_inputs'], 0)
            self.assertEqual(self.ledger.read_bytes(), saved)

    def test_paused_and_conflicting_profiles(self):
        self.f.control.write_text(json.dumps(dict(self.f.policy, global_paused=True)))
        self.held()
        self.f.control.write_text(json.dumps(self.f.policy))
        self.f.argv.append('--gemini-dir=/home')
        self.held()

    def test_no_retry_after_repair_and_next_event_only(self):
        self.assertEqual(self.f.tick(), 'native_received')
        self.assertEqual(len(self.f.sends),1)
        with patch.object(self.m, '_normal_cycle') as normal:
            self.m.step(self.f.g, dict(panel_inventory=[self.f.row]), self.home, self.f.w)
            normal.assert_called_once()
        self.assertEqual(len(self.f.sends),1)

    def test_no_disposition_for_partial_read_or_changed_file(self):
        real = self.m.receipt
        def late(*args):
            yes = real(*args)
            with self.f.log.open('ab') as log:
                log.write(b'changed\n')
            return yes
        with patch.object(self.m, 'receipt', side_effect=late):
            self.held()
        self.f.log.write_bytes(self.f.log.read_bytes()[:-1])
        self.held()

    def test_window_ambiguity_and_competing_input(self):
        self.f.confirm(step=13)
        self.held()

    def test_malformed_or_oversized_plan_skips_once(self):
        for plan in ([], {}, {'bad':{}}, {str(i).zfill(64):{} for i in range(9)}):
            self.f.g.guard_config['agy_receipt_repair'] = plan
            self.f.g._agy_receipt_cycle_done = False
            snap = dict(panel_inventory=[self.f.row])
            with patch.object(self.m, '_normal_cycle') as normal:
                self.m.step(self.f.g, snap, self.home, self.f.w)
                normal.assert_not_called()
                self.assertEqual(snap['agy_524']['hold'], 'invalid_receipt_plan')
                self.m.step(self.f.g, snap, self.home, self.f.w)
                normal.assert_called_once()
