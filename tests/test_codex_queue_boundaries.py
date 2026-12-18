"""Offline checks for both installed layouts, with real temporary ledgers."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests.test_watch import grid_payload, span


class QueueBoundaries(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.root = Path(fixture.name).resolve()
        self.target = dict(surface_id='surface-uuid', workspace_id='workspace-uuid')
        self.runtime = SimpleNamespace(delivery_status='confirmed', send_count=1)
        self.evidence = dict(session_id='first', pid=120, process_start=1,
                             turn_id='failed', completed_at=100, signature=[1, 2, 3])
        self.msg = '任务请继续'
        self.entry = dict(empty=True, draft='', editable=True, queued=[self.msg])
        self.draft = dict(empty=False, draft=self.msg, editable=False, queued=[])
        self.edit, self.enter = Mock(), Mock()
        self.ledger = self.root / 'queue.json'

    def layouts(self):
        root = Path(__file__).resolve().parents[1]
        paths = (root, root / 'integrations/herdr/runtime')
        for path in paths:
            if not (path / 'cmux_codex_watch.py').is_file():
                self.assertEqual(path, root)
                continue
            with patch.dict(sys.modules), patch.object(
                    sys, 'path', [str(path), *sys.path]), patch('time.sleep'):
                for name in list(sys.modules):
                    if name.startswith(('ccc_', 'cmux_', 'claude_')):
                        del sys.modules[name]
                import ccc_codex_queue as q
                import cmux_codex_watch as watch
                self.assertEqual(Path(q.__file__).resolve().parent, path)
                self.assertEqual(Path(watch.__file__).resolve().parent, path)
                self.ledger = self.root / (path.name + '.json')
                self.edit.reset_mock()
                self.enter.reset_mock()
                yield q, watch

    def step(self, q, views, allowed=None, evidence=None):
        recovery = q.QueueRecovery(self.ledger, self.root / 'bindings', self.root, self.msg)
        recovery.evidence = Mock(return_value=evidence or self.evidence)
        recovery.recover(self.target, self.runtime, read_view=Mock(side_effect=views),
                         edit_queued=self.edit, enter=self.enter,
                         authorized=allowed or Mock(return_value=True))
        record, = json.loads(self.ledger.read_bytes()).values()
        return record['phase']

    def test_changed_draft_stays_retired_after_reopen(self):
        for q, _ in self.layouts():
            self.assertEqual(self.step(q, [self.entry, dict(self.draft, draft='other')]), 'draft_changed')
            self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
            self.enter.assert_not_called()
            self.edit.assert_called_once()

    def test_lost_ack_does_not_replay_after_reopen(self):
        for q, _ in self.layouts():
            self.enter.side_effect = TimeoutError()
            self.assertEqual(self.step(q, [self.entry, self.draft]), 'submitting')
            self.assertEqual(self.step(q, [self.draft]), 'submitting')
            self.enter.assert_called_once()
            self.edit.assert_called_once()

    def test_refusal_before_edit_allows_one_fresh_try(self):
        for q, _ in self.layouts():
            self.edit.side_effect = [False, True]
            self.assertEqual(self.step(q, [self.entry]), 'edit_refused')
            self.assertEqual(self.step(q, [self.entry, self.draft]), 'submitted')
            self.assertEqual(self.step(q, [self.entry]), 'submitted')
            self.enter.assert_called_once()

    def test_pause_does_not_revoke_intact_draft(self):
        for q, _ in self.layouts():
            self.assertEqual(self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False])), 'edited')
            self.assertEqual(self.step(q, [self.draft]), 'submitted')
            self.enter.assert_called_once()
            self.edit.assert_called_once()

    def test_replaced_transcript_cannot_finish_old_edit(self):
        for q, _ in self.layouts():
            self.assertEqual(self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False])), 'edited')
            self.step(q, [self.draft], evidence=dict(self.evidence, signature=[9, 2, 3]))
            self.enter.assert_not_called()

    def test_unconfirmed_legacy_entry_does_not_reclaim_text(self):
        for q, _ in self.layouts():
            self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False]))
            data = json.loads(self.ledger.read_bytes())
            next(iter(data.values()))['phase'] = 'unconfirmed'
            self.ledger.write_text(json.dumps(data))
            self.assertEqual(self.step(q, [self.draft]), 'unconfirmed')
            self.enter.assert_not_called()

    def test_queue_content_and_explicit_hint(self):
        for q, watch in self.layouts():
            header = ['• Messages to be submitted after next tool call (press esc to',
                      '  interrupt and send immediately)']
            entry = ['  ↳ ' + self.msg]
            hint = ['  alt + up to edit last queued message']
            for tail, expected in [(hint, True), ([], False), (entry + hint, False),
                                   (['    second line'] + hint, False), ([''] + hint, False),
                                   (['alt+up to edit last queued message?'], False)]:
                grid = watch.Grid.from_rpc(grid_payload(header + entry + tail), 'surface-uuid')
                actual = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                self.assertEqual(actual['editable'], expected, (tail, actual))

    def test_multiline_draft_with_cursor_on_first_line(self):
        for q, watch in self.layouts():
            for msg in (self.msg, 'Reply only OK. Do not use tools. End the turn.'):
                grid = grid_payload([], composer='busy')['render_grid']
                row = grid['cursor']['row']
                text = next(s for s in grid['row_spans'] if s['text'] == 'real user input')
                text.update(text=msg, cell_width=len(msg) if msg.isascii() else 2 * len(msg))
                grid['cursor']['column'] = 2 + text['cell_width']
                for extra in ('', 'second line', 'gpt-5.6-sol xhigh'):
                    if extra:
                        grid['row_spans'].append(span(row + 1, 2, extra))
                    current = watch.Grid.from_rpc(grid, 'surface-uuid')
                    actual = q.queue_frame(current, *watch._composer_status(current), msg)
                    self.assertEqual(actual['draft'], '' if extra else msg)
                    if extra:
                        grid['row_spans'].pop()

    def frame(self, watch, case):
        grid = grid_payload([], composer='placeholder' if case == 'empty' else 'busy')['render_grid']
        grid['full'] = case != 'partial'
        cursor = grid['cursor']
        row = cursor['row']
        spans = grid['row_spans']
        if case not in ('empty', 'changed', 'changed_space'):
            text = next(s for s in spans if s['text'] == 'real user input')
            text.update(text=self.msg, cell_width=2 * len(self.msg))
            cursor['column'] = 2 + text['cell_width']
        if case == 'hidden':
            cursor['visible'] = False
        elif case == 'moved':
            cursor['column'] -= 2
        elif case == 'multiline':
            spans.append(span(row + 1, 2, 'second line'))
        elif case in ('bordered_first', 'bordered_last'):
            second = 'SYNTHETIC_SECOND_LINE'
            border = '─' * grid['columns']
            grid['rows'] = row + 5
            grid['row_spans'] = [s for s in spans if s['row'] <= row] + [
                span(row - 1, 0, border), span(row + 1, 2, second), span(row + 2, 0, border),
                span(row + 3, 0, '  gpt-5.4 default · /tmp/demo · Local test'),
                span(row + 4, 0, '  f9 to queue message'),
            ]
            if case == 'bordered_last':
                cursor.update(row=row + 1, column=2 + len(second))
        elif case == 'changed_space':
            text = next(s for s in spans if s['text'] == 'real user input')
            cursor['column'] = text['column'] + text['cell_width']
            spans.append(span(row, cursor['column'], ' '))
        elif case == 'menu':
            spans.append(span(row - 1, 0, 'Would you like to continue?'))
        elif case == 'working':
            spans.append(span(row - 1, 0, '• Working (4s • esc to interrupt)'))
        elif case == 'right_space':
            spans.append(span(row, cursor['column'], ' '))
        elif case in ('dim_space', 'invisible_space'):
            grid['styles'].append(dict(id=5, invisible=case == 'invisible_space', faint=case == 'dim_space'))
            spans.append(span(row, cursor['column'], ' ', 5))
        elif case == 'merged_space':
            text['text'] += ' '
            text['cell_width'] += 1
        elif case == 'cursor_past_end':
            cursor['column'] += 1
        elif case == 'filled_tail':
            spans.append(span(row, cursor['column'], ' ' * (grid['columns'] - cursor['column'])))
        elif case == 'next_line_space':
            spans.append(span(row + 1, 2, '   '))
        return watch.Grid.from_rpc(grid, self.target['surface_id'])

    def observe(self, q, watch, case, *, neighbor=False):
        recovery = q.QueueRecovery(self.ledger, self.root / 'bindings', self.root, self.msg)
        daemon = watch.WatchDaemon.__new__(watch.WatchDaemon)
        daemon.codex_queue_recovery = recovery
        daemon.config = dict(mode='armed', global_paused=True)
        recovery.next_probe[self.target['surface_id']] = float('inf')
        state = (watch.ScreenState('idle') if case == 'bare_idle' else
                 watch.classify_grid(self.frame(watch, case)))
        target = dict(self.target, surface_id='neighbor') if neighbor else self.target
        client = Mock()
        daemon._recover_stranded_codex_queue(target, watch.TargetRuntime(), state, client, Mock())
        client.send_key.assert_not_called()
        client.edit_codex_queued_prompt.assert_not_called()
        self.enter.assert_not_called()
        self.edit.assert_called_once()
        record, = json.loads(self.ledger.read_bytes()).values()
        return record['phase']

    def retain_confirmed_draft(self, q, case):
        self.ledger = self.root / (Path(q.__file__).parent.name + '-' + case + '.json')
        self.edit.reset_mock()
        self.enter.reset_mock()
        self.assertEqual(self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False])), 'edited')

    def test_retyped_draft_after_observed_change_is_never_submitted(self):
        for q, watch in self.layouts():
            for case in ('changed', 'multiline', 'bordered_first', 'bordered_last', 'changed_space'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    self.retain_confirmed_draft(q, case)
                    self.assertEqual(self.observe(q, watch, case), 'draft_changed')
                    self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
                    self.enter.assert_not_called()

    def test_cleared_draft_before_replay_revokes_only_edited_record(self):
        for q, watch in self.layouts():
            self.retain_confirmed_draft(q, 'empty')
            self.assertEqual(self.observe(q, watch, 'empty', neighbor=True), 'edited')
            self.assertEqual(self.observe(q, watch, 'empty'), 'draft_changed')
            self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
            self.enter.assert_not_called()

    def test_inconclusive_observation_preserves_only_a_confirmed_draft(self):
        for q, watch in self.layouts():
            for case in ('bare_idle', 'hidden', 'partial', 'menu', 'working', 'moved'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    self.retain_confirmed_draft(q, case)
                    self.assertEqual(self.observe(q, watch, case), 'edited')
                    grid = self.frame(watch, 'intact')
                    original = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                    self.assertEqual(self.step(q, [original]), 'submitted')
                    self.assertEqual(self.step(q, [original]), 'submitted')
                    self.enter.assert_called_once()
                    self.edit.assert_called_once()

    def test_queue_and_composer_spaces_never_grant_edit(self):
        for q, watch in self.layouts():
            for hint in ('    ⇧← edit last queued message', '  alt + up to edit last queued message'):
                for case in ('clean', 'entry', 'split_entry', 'composer', 'hidden_space', 'hint'):
                    with self.subTest(layout=Path(q.__file__).parent.name, hint=hint, case=case):
                        entry = '  ↳ ' + self.msg
                        rows = ['• Queued follow-up inputs', entry, hint]
                        raw = grid_payload(rows)['render_grid']
                        raw['full'] = True
                        spans = raw['row_spans']
                        if case in ('entry', 'hint'):
                            part = spans[1 if case == 'entry' else 2]
                            part['text'] += ' '
                            part['cell_width'] += 1
                        elif case == 'split_entry':
                            spans.append(span(1, 4 + 2 * len(self.msg), ' '))
                        elif case in ('composer', 'hidden_space'):
                            row = raw['cursor']['row']
                            spans[:] = [s for s in spans if not (s['row'] == row and s['column'] == 2)]
                            spans.append(span(row, 2, ' ', 2 if case == 'hidden_space' else 0))
                        grid = watch.Grid.from_rpc(raw, 'surface-uuid')
                        view = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                        self.assertEqual(view['editable'], case == 'clean')

    def test_reopen_after_whitespace_change_never_restores_ownership(self):
        for q, watch in self.layouts():
            for case in ('right_space', 'merged_space', 'next_line_space', 'cursor_past_end',
                         'filled_tail', 'dim_space', 'invisible_space'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    self.retain_confirmed_draft(q, case)
                    self.assertEqual(self.observe(q, watch, case), 'draft_changed')
                    self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
                    self.enter.assert_not_called()

    def test_edit_echo_with_trailing_space_cannot_claim_later_text(self):
        for q, watch in self.layouts():
            for case in ('right_space', 'merged_space', 'next_line_space', 'cursor_past_end',
                         'filled_tail', 'dim_space', 'invisible_space'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    self.ledger = self.root / (Path(q.__file__).parent.name + '-echo-' + case + '.json')
                    grid = self.frame(watch, case)
                    view = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                    self.assertEqual(self.step(q, [self.entry, view]), 'draft_changed')
                    self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
                    self.enter.assert_not_called()

    def test_faint_placeholder_padding_does_not_authorize_other_spaces(self):
        for q, watch in self.layouts():
            for case in ('placeholder', 'plain', 'split', 'truncated', 'different', 'invisible'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    raw = grid_payload(['• Queued follow-up inputs', '  ↳ ' + self.msg,
                                        '    ⇧← edit last queued message'])['render_grid']
                    raw['full'] = True
                    row = raw['cursor']['row']
                    hint = next(s for s in raw['row_spans'] if s['row'] == row and s['column'] == 2)
                    text = 'Ask Codex to do anything' if case != 'different' else 'Other text'
                    width = raw['columns'] - 2 - int(case == 'truncated')
                    if case == 'split':
                        raw['row_spans'].append(span(row, 2 + len(text), ' ' * (width - len(text))))
                        width = len(text)
                    hint.update(text=text.ljust(width), cell_width=width, style_id=0 if case == 'plain' else 2)
                    if case == 'invisible':
                        raw['styles'][2]['invisible'] = True
                    grid = watch.Grid.from_rpc(raw, 'surface-uuid')
                    view = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                    self.assertEqual(view['editable'], case == 'placeholder')

    def test_raw_cells_at_final_submit_cannot_be_reclaimed(self):
        from tests.test_public_cmux_429 import PublicCmuxRetryTests
        case = PublicCmuxRetryTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.prepare('queue')
        case.probe.return_value = (0.0, True, {})
        write = case.recovery.write_attempt

        def add_space(key, record):
            write(key, record)
            if record['phase'] == 'submitting':
                raw = case.client.payload['render_grid']
                cursor = raw['cursor']
                raw['row_spans'].append(span(cursor['row'], cursor['column'], ' '))

        with patch.object(case.recovery, 'write_attempt', side_effect=add_space):
            case.cycle()
        self.assertEqual([r['phase'] for r in case.recovery.attempts.values()], ['draft_changed'])
        case.client.payload['render_grid']['row_spans'].pop()
        case.cycle()
        case.client.edit_codex_queued_prompt.assert_called_once()
        case.client.send_key.assert_not_called()

    def test_independent_spaces_cannot_authorize_enter(self):
        for q, watch in self.layouts():
            for case in ('right_space', 'next_line_space'):
                with self.subTest(layout=Path(q.__file__).parent.name, case=case):
                    self.retain_confirmed_draft(q, case)
                    grid = self.frame(watch, case)
                    view = q.queue_frame(grid, *watch._composer_status(grid), self.msg)
                    self.step(q, [view])
                    self.enter.assert_not_called()
                    self.edit.assert_called_once()

    def test_failed_initial_readback_cannot_claim_later_text(self):
        for q, _ in self.layouts():
            with self.subTest(layout=Path(q.__file__).parent.name):
                self.step(q, [self.entry, TimeoutError('readback unavailable')])
                self.step(q, [self.draft])
                self.enter.assert_not_called()
                self.edit.assert_called_once()

    def test_legacy_edited_without_readback_cannot_claim_later_text(self):
        for q, _ in self.layouts():
            with self.subTest(layout=Path(q.__file__).parent.name):
                self.retain_confirmed_draft(q, 'legacy')
                key, = json.loads(self.ledger.read_bytes())
                old = dict(self.target, **self.evidence, message=self.msg, phase='edited', at=100)
                self.ledger.write_text(json.dumps({key: old}))
                self.step(q, [self.draft])
                self.enter.assert_not_called()
                self.edit.assert_called_once()

    def test_delayed_edit_paint_never_repeats_the_key(self):
        for q, _ in self.layouts():
            self.assertEqual(self.step(q, [self.entry, self.entry, self.draft]), 'submitted')
            self.edit.assert_called_once()
            self.enter.assert_called_once()

    def test_unchanged_queue_timeout_does_not_claim_future_draft(self):
        for q, _ in self.layouts():
            self.assertEqual(self.step(q, [self.entry] * 4), 'draft_changed')
            self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
            self.edit.assert_called_once()
            self.enter.assert_not_called()
