"""Unit tests for pure cmux (non-Herdr) AGY 524/502 continuation in ccc_herdr_agy."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'integrations/herdr/guard'))
sys.path.insert(0, str(ROOT))

import ccc_herdr_agy as agy


class CmuxAgyTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.root = Path(self.td.name).resolve()
        self.sid = '11111111-2222-3333-4444-555555555551'
        self.tid = '11111111-2222-3333-4444-555555555552'
        self.ws = 'AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEE1'
        self.sf = 'AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEE2'
        self.exe = self.root / 'agy.real'
        self.exe.write_text('#!/bin/sh\n')
        os.chmod(self.exe, 0o755)
        st = self.exe.stat()
        self.agy_pin = [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]

        self.cmux_bin = self.root / 'cmux'
        self.cmux_bin.write_text('#!/bin/sh\n')
        os.chmod(self.cmux_bin, 0o755)

        self.ccc_cfg = self.root / 'config.json'
        self.ccc_cfg.write_text(json.dumps({
            'mode': 'armed',
            'global_paused': False,
            'agy_enabled': True,
            'discovery_excluded_surface_ids': ['HERDR-OWNED-SURFACE'],
            'agy_excluded_workspace_ids': [],
            'workspace_rules': [],
        }))

        store = self.root / 'antigravity-cli'
        (store / 'presence').mkdir(parents=True)
        (store / 'log').mkdir(parents=True)
        (store / 'brain' / self.sid / '.system_generated/logs').mkdir(parents=True)
        self.lock = store / 'presence' / f'{self.sid}.lock'
        self.lock.write_text('lock')
        self.log = store / 'log' / 'cli-20261214_230000.log'
        self.tr = store / 'brain' / self.sid / '.system_generated/logs/transcript.jsonl'
        self.submit = (
            'I1214 23:01:00.000000  100 latency_breakdown.go:168] SEND_USER_CASCADE_MESSAGE_LATENCY '
            f'latency breakdown: map[cascade_id:{self.sid} status:OK trajectory_id:{self.tid} extra:0]\n'
        )
        self.err524 = (
            'E1214 23:02:00.000000 100 errorreport.go:282] '
            'agent executor error: generating and executing: Error 524, Message: , '
            'Status: 524 Origin Time-out, Details: []\n'
        )
        self.log.write_text(self.submit + self.err524)
        self.tr.write_text(json.dumps({
            'step_index': 839, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
            'status': 'DONE', 'created_at': '2026-12-14T15:01:00Z', 'content': 'ok',
        }) + '\n')

    def tearDown(self):
        self.td.cleanup()

    def test_screen_plain_and_survey_plain(self):
        rule = '─' * 60
        footer = '? for shortcuts                 Gemini 4 Neon · medium'
        frame = '\n'.join([
            '⚠ agent executor error: generating and executing: Error 524, Message: , Status: 524 Origin Time-out, Details: []',
            f'Error ID: {self.tid}-840',
            '',
            rule,
            '>',
            rule,
            footer,
        ])
        self.assertEqual(agy.screen_plain(frame), ('generation', self.tid, 840))
        # Draft text inside composer MUST be rejected
        draft = frame.replace('\n>\n', '\n> user draft\n')
        with self.assertRaisesRegex(agy.Hold, '^draft_or_unknown$'):
            agy.screen_plain(draft)
        # Plain survey frame matches screen_survey_plain
        survey = '\n'.join([
            '⚠ agent executor error: generating and executing: Error 524, Message: , Status: 524 Origin Time-out, Details: []',
            f'Error ID: {self.tid}-840',
            '',
            agy.SURVEY_LINE1_PLAIN,
            agy.SURVEY_LINE2_PLAIN,
            '',
            footer,
        ])
        self.assertEqual(agy.screen_survey_plain(survey), ('generation', self.tid, 840))

    def test_step_cmux_agy_submits_once_and_skips_herdr_surfaces(self):
        rule = '─' * 60
        footer = '? for shortcuts                 Gemini 4 Neon · medium'
        screen_text = '\n'.join([
            '⚠ agent executor error: generating and executing: Error 524, Message: , Status: 524 Origin Time-out, Details: []',
            f'Error ID: {self.tid}-840',
            '',
            rule,
            '>',
            rule,
            footer,
        ])
        top_payload = {
            'windows': [{
                'workspaces': [{
                    'id': self.ws,
                    'panes': [{
                        'surfaces': [
                            # Herdr-owned surface MUST be skipped!
                            {'id': 'HERDR-OWNED-SURFACE', 'foreground_pgids': [9999],
                             'processes': [{'pid': 9999, 'pgid': 9999, 'path': str(self.exe)}]},
                            # Pure cmux AGY surface
                            {'id': self.sf, 'foreground_pgids': [6278],
                             'processes': [{'pid': 6278, 'pgid': 6278, 'path': str(self.exe)}]},
                        ]
                    }]
                }]
            }]
        }
        sent = []

        def fake_cmux_run(cmux_bin, args, timeout=6):
            if args[:2] == ['--json', '--id-format']:
                return SimpleNamespace(returncode=0, stdout=json.dumps(top_payload), stderr='')
            if args[0] == 'read-screen':
                return SimpleNamespace(returncode=0, stdout=screen_text, stderr='')
            if args[0] in ('send', 'send-key'):
                sent.append(args)
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            raise AssertionError(f'unexpected cmux args: {args}')

        st_lock = self.lock.lstat()
        st_log = self.log.lstat()
        wfiles = {
            self.lock: {'device': st_lock.st_dev, 'inode': st_lock.st_ino},
            self.log: {'device': st_log.st_dev, 'inode': st_log.st_ino},
        }
        guard = SimpleNamespace(
            guard_config={
                'armed': True,
                'agy_524': True,
                'agy_binary': str(self.exe),
                'agy_pin': self.agy_pin,
                'ccc_config': str(self.ccc_cfg),
                'observer': {'cmux_binary': str(self.cmux_bin)},
            },
            process=lambda pid: {'pid': pid, 'birth': [100, 1], 'executable': str(self.exe), 'argv': [str(self.exe)]},
        )
        state = self.root / 'state'
        state.mkdir()
        wire = SimpleNamespace(
            PROTECTED_PID=0,
            PROTECTED_SURFACE='PROTECTED',
            atomic=lambda p, data: (p.write_text(json.dumps(data)), os.chmod(p, 0o600)),
            single_input_wire_proven=lambda a: a.get('input_operations') == 1 and a.get('wire_requests') == 1,
            retryable_zero_input=lambda a: False,
        )
        snapshot = {'panel_inventory': []}
        with mock.patch.object(agy, '_cmux_run', side_effect=fake_cmux_run), \
             mock.patch('ccc_codex_queue.process_writable_files', return_value=wfiles):
            agy.step(guard, snapshot, state, wire)
            self.assertEqual(len(snapshot['agy_524']['panels']), 1)
            self.assertEqual(snapshot['agy_524']['panels'][0]['session'], 'cmux')
            self.assertEqual(snapshot['agy_524']['panels'][0]['status'], 'submitted')
            self.assertEqual(sent, [
                ['send', '--workspace', self.ws, '--surface', self.sf, '任务请继续'],
                ['send-key', '--workspace', self.ws, '--surface', self.sf, 'enter'],
            ])
            # Second cycle before receipt -> pending_no_replay, NO duplicate send!
            snapshot2 = {'panel_inventory': []}
            agy.step(guard, snapshot2, state, wire)
            self.assertEqual(snapshot2['agy_524']['panels'][0]['status'], 'pending_no_replay')
            self.assertEqual(len(sent), 2)
            # Confirm native receipt (timestamp >= write_started_at) -> native_received
            from datetime import datetime, timezone
            latest = max(agy.load(state / agy.LEDGER)['attempts'].values(), key=lambda a: a.get('write_started_at', 0))
            when = latest['write_started_at'] + 0.25
            clock = datetime.fromtimestamp(when).strftime('%m%d %H:%M:%S.%f')
            with self.tr.open('a') as f:
                f.write(json.dumps({
                    'step_index': 841, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                    'status': 'DONE', 'created_at': datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                    'content': '<USER_REQUEST>\n任务请继续\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>',
                }) + '\n')
            with self.log.open('a') as f:
                f.write(self.submit.replace('1214 23:01:00.000000', clock))
            snapshot3 = {'panel_inventory': []}
            agy.step(guard, snapshot3, state, wire)
            self.assertEqual(snapshot3['agy_524']['panels'][0]['status'], 'native_received')

    def test_agy_autoupdate_old_binary_and_codesign_verification(self):
        agy_bin = str(self.exe)
        old_exe = self.root / 'agy.real.1797309668041428000.old'
        old_exe.write_text('#!/bin/sh\n')
        os.chmod(old_exe, 0o755)
        self.assertTrue(agy.is_agy_executable_path(agy_bin, agy_bin))
        self.assertTrue(agy.is_agy_executable_path(str(old_exe), agy_bin))
        # Different directory or non-numeric suffix MUST be rejected
        self.assertFalse(agy.is_agy_executable_path(str(self.root / 'agy.real.evil'), agy_bin))
        self.assertFalse(agy.is_agy_executable_path('/tmp/agy.real.1797309668041428000.old', agy_bin))
        # argv0 equal to agy_binary while exe is renamed .old MUST be accepted
        self.assertTrue(agy._valid_agy_argv0(agy_bin, old_exe, agy_bin))
        # Pin mismatch with unsigned binary -> binary_changed
        agy._VERIFIED_AGY_SIGNATURES.clear()
        with mock.patch.object(agy, '_verify_codesign_identity', return_value=False):
            with self.assertRaisesRegex(agy.Hold, '^binary_changed$'):
                agy._verify_agy_binary(old_exe, {'agy_pin': [0, 0, 0, 0]})
        # Pin mismatch with valid Google LLC codesign -> accepted and cached
        agy._VERIFIED_AGY_SIGNATURES.clear()
        with mock.patch.object(agy, '_verify_codesign_identity', return_value=True) as spy:
            agy._verify_agy_binary(old_exe, {'agy_pin': [0, 0, 0, 0]})
            agy._verify_agy_binary(old_exe, {'agy_pin': [0, 0, 0, 0]})
            self.assertEqual(spy.call_count, 1)


if __name__ == '__main__':
    unittest.main()
