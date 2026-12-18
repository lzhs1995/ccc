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
        self._submit_and_reconcile(tagged=False)

    def test_step_cmux_agy_tagged_receipt_never_replays(self):
        self._submit_and_reconcile(tagged=True)

    def test_step_cmux_agy_tagged_receipt_beyond_transcript_tail(self):
        self._submit_and_reconcile(tagged=True, grow_after_receipt=True)

    def _submit_and_reconcile(self, *, tagged, grow_after_receipt=False):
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
            nonlocal screen_text
            if args[:2] == ['--json', '--id-format']:
                return SimpleNamespace(returncode=0, stdout=json.dumps(top_payload), stderr='')
            if args[0] == 'read-screen':
                return SimpleNamespace(returncode=0, stdout=screen_text, stderr='')
            if args[0] in ('send', 'send-key'):
                sent.append(args)
                if args[0] == 'send' and args[-1] == agy.PROMPT:
                    screen_text = screen_text.replace('\n>\n', '\n> ' + agy.PROMPT + '\n')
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
                if grow_after_receipt:
                    # Keep valid JSONL rows in the tail while moving the original input outside it.
                    receipt_end = f.tell()
                    for step in range(842, 917):
                        f.write(json.dumps({
                            'step_index': step, 'type': 'PLANNER_RESPONSE', 'source': 'MODEL',
                            'status': 'DONE', 'content': 'x' * 8192,
                        }) + '\n')
                    self.assertGreater(f.tell() - receipt_end, 512 * 1024)
            submit = self.submit.replace('1214 23:01:00.000000', clock)
            prefix = self.log.read_text()
            if tagged:
                line = (f'I{clock}  100 server.go:19] Sending user message to conversation '
                        f'{self.sid} (items=1, media=0, tags=0)\n')
                self.log.write_text(prefix + line.replace('tags=0', 'tags=1') + submit)
                rejected = {'panel_inventory': []}
                agy.step(guard, rejected, state, wire)
                self.assertEqual(rejected['agy_524']['panels'][0]['status'], 'pending_no_replay')
                self.assertEqual(len(sent), 2)
                prefix += line
            self.log.write_text(prefix + submit)
            snapshot3 = {'panel_inventory': []}
            agy.step(guard, snapshot3, state, wire)
            self.assertEqual(snapshot3['agy_524']['panels'][0]['status'], 'native_received')
            self.assertEqual(len(sent), 2)

            if grow_after_receipt:
                original = agy.load(state / agy.LEDGER)['attempts']
                self.assertEqual([a['phase'] for a in original.values()], ['native_received'])
                after = {'panel_inventory': []}
                agy.step(guard, after, state, wire)
                self.assertNotEqual(after['agy_524']['panels'][0]['status'], 'native_received')
                self.assertEqual(agy.load(state / agy.LEDGER)['attempts'], original)
                self.assertEqual(len(sent), 2)

    def _survey_fixture(self):
        # Real parsers and on-disk ledger, synthetic files and transport.
        rule = '─' * 60
        head = ['⚠ ' + agy.PREFIX + 'generating and executing' + agy.SUFFIX,
                f'Error ID: {self.tid}-840', '']
        footer = '? for shortcuts                 Gemini 4 Neon · medium'
        survey = '\n'.join(head + [agy.SURVEY_LINE1_PLAIN, agy.SURVEY_LINE2_PLAIN, '', footer])
        empty = '\n'.join(head + [rule, '>', rule, footer])
        pid = 6278
        surface = dict(id=self.sf, foreground_pgids=[pid],
                       processes=[dict(pid=pid, pgid=pid, path=str(self.exe))])
        workspace = dict(id=self.ws, panes=[dict(surfaces=[surface])])
        process = dict(pid=pid, birth=[100, 1], executable=str(self.exe), argv=[str(self.exe)])
        echo = empty.replace('\n>\n', '\n> ' + agy.PROMPT + '\n')
        panel = SimpleNamespace(frame=survey, empty=empty, process=process, surface=surface,
                                echo=echo, after_text=None, after_first_echo=None,
                                echo_delay=0, echo_reads=0, text_sent=False,
                                workspace=workspace, returncode=0, saved=None, sent=[], cycle=set())
        item = dict(workspace_id=self.ws, surface_id=self.sf, pid=pid)
        guard = SimpleNamespace(
            guard_config=dict(armed=True, agy_524=True, agy_binary=str(self.exe),
                              agy_pin=self.agy_pin, ccc_config=str(self.ccc_cfg)),
            process=lambda _: dict(panel.process))
        wire = SimpleNamespace(PROTECTED_PID=0, PROTECTED_SURFACE='PROTECTED',
                               retryable_zero_input=lambda _: False)
        files = {p: dict(device=p.stat().st_dev, inode=p.stat().st_ino) for p in (self.log, self.lock)}
        path = self.root / agy.LEDGER

        def run(_, args, timeout=6):
            if args[:2] == ['--json', '--id-format']:
                top = dict(windows=[dict(workspaces=[workspace])])
                return SimpleNamespace(returncode=0, stdout=json.dumps(top))
            if args[0] == 'read-screen':
                frame = panel.frame
                if panel.text_sent:
                    panel.echo_reads += 1
                    if panel.echo_reads <= panel.echo_delay:
                        frame = panel.empty
                    elif panel.echo_reads == panel.echo_delay + 1 and panel.after_first_echo:
                        panel.after_first_echo()
                return SimpleNamespace(returncode=0, stdout=frame)
            self.assertIn(args[0], ('send', 'send-key'))
            panel.sent.append(args)
            if args[0] == 'send' and args[-1] == agy.PROMPT:
                panel.text_sent = True
                panel.frame = panel.echo
                if panel.after_text:
                    panel.after_text(panel)
            if args[0] == 'send-key' and args[-1] == 'enter':
                self.assertGreater(panel.echo_reads, panel.echo_delay)
                self.assertEqual(panel.frame, panel.echo)
            return SimpleNamespace(returncode=panel.returncode, stderr='')

        def tick():
            ledger = agy.load(path)
            config = json.loads(self.ccc_cfg.read_text())

            def save():
                path.write_text(json.dumps(ledger))
                path.chmod(0o600)
                self.assertEqual(agy.load(path), ledger)
                if panel.saved:
                    panel.saved(ledger)

            with (mock.patch.object(agy, '_cmux_run', side_effect=run),
                  mock.patch('ccc_codex_queue.process_writable_files', return_value=files)):
                return agy._cmux_panel(guard, self.cmux_bin, item, config, wire, ledger, save, panel.cycle)

        panel.tick = tick
        panel.load = lambda: agy.load(path)
        return panel

    def test_cmux_survey_requires_later_empty_frame_and_preserves_zero(self):
        p = self._survey_fixture()
        self.assertEqual(p.tick(), 'survey_submitted')
        skip = ['send', '--workspace', self.ws, '--surface', self.sf, '0']
        self.assertEqual(p.sent, [skip])
        p.frame = p.empty
        with self.assertRaisesRegex(agy.Hold, '^survey_wait_next_cycle$'):
            p.tick()
        p.cycle.clear()
        p.frame = p.empty.replace('\n>\n', '\n> 0\n')
        with self.assertRaisesRegex(agy.Hold, '^draft_or_unknown$'):
            p.tick()
        self.assertEqual(p.sent, [skip])
        p.frame = p.empty
        self.assertEqual(p.tick(), 'submitted')
        self.assertEqual(p.sent, [skip, skip[:-1] + [agy.PROMPT],
                                  ['send-key', '--workspace', self.ws, '--surface', self.sf, 'enter']])

    def _reject_after_text(self, change, *, after_survey=False):
        p = self._survey_fixture()
        if after_survey:
            self.assertEqual(p.tick(), 'survey_submitted')
            p.cycle.clear()
        p.frame = p.empty
        p.after_text = change
        expected = [['send', '--workspace', self.ws, '--surface', self.sf, text]
                    for text in (['0', agy.PROMPT] if after_survey else [agy.PROMPT])]
        config, transcript = self.ccc_cfg.read_bytes(), self.tr.read_bytes()
        try:
            outcome = p.tick()
        except agy.Hold:
            pass
        else:
            self.assertNotIn(outcome, ('submitted', 'native_received', 'native_observed'))
        self.assertTrue(p.text_sent)
        self.assertEqual(p.sent, expected)
        attempt, = p.load()['attempts'].values()
        self.assertEqual(attempt['input_operations'], 1)
        self.assertEqual(attempt['phase'], 'write_unknown')

        # Reload the same on-disk ledger in a fresh cycle, with every gate open
        # and the old empty error frame visible again. Neither key may be retried.
        if self.ccc_cfg.read_bytes() != config:
            self.ccc_cfg.write_bytes(config)
        if self.tr.read_bytes() != transcript:
            self.tr.write_bytes(transcript)
        again = self._survey_fixture()
        again.frame = again.empty
        try:
            outcome = again.tick()
        except agy.Hold:
            pass
        else:
            self.assertNotIn(outcome, ('submitted', 'native_received', 'native_observed'))
        self.assertEqual(again.sent, [])
        pending, = again.load()['attempts'].values()
        self.assertEqual(pending['intent_id'], attempt['intent_id'])
        self.assertEqual(pending['input_operations'], 1)

    def test_cmux_zero_after_prompt_with_prior_survey_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.empty.replace('\n>\n', '\n> 0\n')),
                                after_survey=True)

    def test_cmux_zero_after_prompt_without_survey_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.empty.replace('\n>\n', '\n> 0\n')))

    def test_cmux_different_draft_after_prompt_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.echo.replace(agy.PROMPT, agy.PROMPT + ' draft')))

    def test_cmux_changed_error_after_prompt_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.echo.replace('-840', '-841')))

    def test_cmux_no_echo_after_prompt_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.empty))

    def test_cmux_paused_after_prompt_never_enters(self):
        def pause(_):
            cfg = json.loads(self.ccc_cfg.read_text())
            cfg['global_paused'] = True
            self.ccc_cfg.write_text(json.dumps(cfg))

        self._reject_after_text(pause)

    def test_cmux_new_process_after_prompt_never_enters(self):
        self._reject_after_text(lambda p: p.process.update(birth=[101, 1]))

    def test_cmux_changed_foreground_after_prompt_never_enters(self):
        self._reject_after_text(lambda p: p.surface.update(foreground_pgids=[9999]))

    def test_cmux_native_progress_after_prompt_never_enters(self):
        def progress(_):
            with self.tr.open('a') as f:
                f.write(json.dumps(dict(step_index=840, type='PLANNER_RESPONSE', source='MODEL',
                                        status='DONE', content='synthetic progress')) + '\n')

        self._reject_after_text(progress)

    def test_cmux_echo_trailing_space_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.echo.replace(agy.PROMPT, agy.PROMPT + ' ')))

    def test_cmux_echo_changed_model_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'frame', p.echo.replace('medium', 'high')))

    def test_cmux_echo_changed_during_final_proof_never_enters(self):
        def drift(p):
            p.after_first_echo = lambda: setattr(p, 'frame', p.echo.replace(agy.PROMPT, 'draft'))

        self._reject_after_text(drift)

    def test_cmux_ordinary_reservation_rechecks_foreground(self):
        for phase in ('intent', 'write_unknown'):
            with self.subTest(phase=phase):
                p = self._survey_fixture()
                p.frame = p.empty

                def change(ledger):
                    if next(iter(ledger['attempts'].values()))['phase'] == phase:
                        p.surface.update(foreground_pgids=[9999])

                p.saved = change
                with self.assertRaisesRegex(agy.Hold, '^placement_changed$'):
                    p.tick()
                self.assertEqual(p.sent, [])
                (self.root / agy.LEDGER).unlink()

    def test_cmux_ordinary_reservation_rechecks_policy(self):
        p = self._survey_fixture()
        p.frame = p.empty

        def pause(ledger):
            if next(iter(ledger['attempts'].values()))['phase'] == 'write_unknown':
                self.ccc_cfg.write_text(json.dumps(dict(mode='armed', global_paused=True)))

        p.saved = pause
        with self.assertRaisesRegex(agy.Hold, '^disabled_or_paused$'):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_ambiguous_blank_prompt_rejected_before_text(self):
        p = self._survey_fixture()
        p.frame = p.empty.replace('\n>\n', '\n>  \n')
        with self.assertRaises(agy.Hold):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_echo_preserves_status_tray_and_line_endings(self):
        p = self._survey_fixture()
        tray = '  ● Agent(worker) · done\n' + '─' * 60 + '\n'
        p.frame = p.empty.replace('? for shortcuts', tray + '? for shortcuts') + '\n\n'
        p.echo = p.echo.replace('? for shortcuts', tray + '? for shortcuts') + '\n\n'
        self.assertEqual(p.tick(), 'submitted')
        self.assertEqual(p.echo_reads, 2)
        self.assertEqual([args[-1] for args in p.sent], [agy.PROMPT, 'enter'])

    def test_cmux_echo_after_delay_limit_never_enters(self):
        self._reject_after_text(lambda p: setattr(p, 'echo_delay', 3))

    def test_cmux_new_route_after_prompt_never_enters(self):
        def change(_):
            config = json.loads(self.ccc_cfg.read_text())
            config['cmux_path'] = '/changed/cmux'
            self.ccc_cfg.write_text(json.dumps(config))

        self._reject_after_text(change)

    def _accept_delayed_echo(self, delay, *, model_only):
        p = self._survey_fixture()
        p.frame = p.empty
        p.echo_delay = delay
        if model_only:
            p.echo = p.echo.replace('? for shortcuts', ' ' * len('? for shortcuts'))
        self.assertEqual(p.tick(), 'submitted')
        self.assertGreater(p.echo_reads, delay)
        self.assertEqual(p.sent, [
            ['send', '--workspace', self.ws, '--surface', self.sf, agy.PROMPT],
            ['send-key', '--workspace', self.ws, '--surface', self.sf, 'enter'],
        ])
        original = list(p.sent)
        p.cycle.clear()
        self.assertEqual(p.tick(), 'pending_no_replay')
        self.assertEqual(p.sent, original)
        self.assertEqual(len(p.load()['attempts']), 1)

    def test_cmux_delayed_echo_shortcuts_footer(self):
        self._accept_delayed_echo(1, model_only=False)

    def test_cmux_delayed_echo_model_only_footer(self):
        self._accept_delayed_echo(2, model_only=True)

    def test_cmux_survey_unknown_not_replayed_after_restart(self):
        p = self._survey_fixture()
        p.returncode = 1
        self.assertEqual(p.tick(), 'write_unknown')
        p.cycle.clear()
        self.assertEqual(p.tick(), 'survey_already_sent')
        self.assertEqual(len(p.sent), 1)
        self.assertEqual(next(iter(p.load()['surveys'].values()))['phase'], 'write_unknown')

    def test_cmux_survey_rereads_after_each_reservation(self):
        for phase in ('intent', 'write_unknown'):
            with self.subTest(phase=phase):
                p = self._survey_fixture()

                def change(ledger):
                    if next(iter(ledger['surveys'].values()))['phase'] == phase:
                        p.frame = p.empty.replace('\n>\n', '\n> 0\n')

                p.saved = change
                with self.assertRaisesRegex(agy.Hold, '^screen_changed$'):
                    p.tick()
                self.assertEqual(p.sent, [])
                self.assertEqual(next(iter(p.load()['surveys'].values()))['phase'], phase)
                (self.root / agy.LEDGER).unlink()

    def test_cmux_survey_hot_pause_after_reservation(self):
        p = self._survey_fixture()

        def pause(ledger):
            if next(iter(ledger['surveys'].values()))['phase'] == 'write_unknown':
                self.ccc_cfg.write_text(json.dumps(dict(mode='armed', global_paused=True)))

        p.saved = pause
        with self.assertRaisesRegex(agy.Hold, '^disabled_or_paused$'):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_survey_rejects_new_foreground(self):
        p = self._survey_fixture()
        p.saved = lambda _: p.surface.update(foreground_pgids=[9999])
        with self.assertRaisesRegex(agy.Hold, '^placement_changed$'):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_survey_rejects_reused_pid(self):
        p = self._survey_fixture()
        p.saved = lambda _: p.process.update(birth=[200, 1])
        with self.assertRaisesRegex(agy.Hold, '^generation_changed$'):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_survey_rejects_native_progress(self):
        p = self._survey_fixture()
        p.saved = lambda _: self.tr.write_text(self.tr.read_text().replace('839', '840'))
        with self.assertRaises(agy.Hold):
            p.tick()
        self.assertEqual(p.sent, [])

    def test_cmux_survey_different_workspace_cannot_continue_old_event(self):
        p = self._survey_fixture()
        self.assertEqual(p.tick(), 'survey_submitted')
        self.ws = 'AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEE3'
        other = self._survey_fixture()
        other.frame = other.empty
        with self.assertRaisesRegex(agy.Hold, '^different_original$'):
            other.tick()
        self.assertEqual(other.sent, [])

    def test_cmux_survey_changed_event_cannot_continue(self):
        p = self._survey_fixture()
        self.assertEqual(p.tick(), 'survey_submitted')
        p.cycle.clear()
        p.frame = p.empty
        self.tr.write_text(self.tr.read_text().replace('"ok"', '"changed"'))
        with self.assertRaisesRegex(agy.Hold, '^different_original$'):
            p.tick()
        self.assertEqual(len(p.sent), 1)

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
