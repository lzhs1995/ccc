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
            with self.subTest(layout=path.name), patch.dict(sys.modules), patch.object(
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

    def test_retyped_draft_after_observed_change_is_never_submitted(self):
        for q, watch in self.layouts():
            self.assertEqual(self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False])), 'edited')
            recovery = q.QueueRecovery(self.ledger, self.root / 'bindings', self.root, self.msg)
            daemon = watch.WatchDaemon.__new__(watch.WatchDaemon)
            daemon.codex_queue_recovery = recovery
            daemon.config = dict(mode='armed', global_paused=True)
            recovery.next_probe['surface-uuid'] = float('inf')
            frame = watch.Grid.from_rpc(grid_payload([], composer='busy'), 'surface-uuid')
            state = watch.classify_grid(frame)
            self.assertEqual(state.kind, 'composer_busy')
            daemon._recover_stranded_codex_queue(self.target, watch.TargetRuntime(), state, Mock(), Mock())
            self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
            self.enter.assert_not_called()

    def test_cleared_draft_before_replay_revokes_only_edited_record(self):
        for q, watch in self.layouts():
            self.assertEqual(self.step(q, [self.entry, self.draft], Mock(side_effect=[True, False])), 'edited')
            recovery = q.QueueRecovery(self.ledger, self.root / 'bindings', self.root, self.msg)
            daemon = watch.WatchDaemon.__new__(watch.WatchDaemon)
            daemon.codex_queue_recovery = recovery
            for surface in ('neighbor', 'surface-uuid'):
                target = dict(self.target, surface_id=surface)
                daemon._recover_stranded_codex_queue(target, watch.TargetRuntime(), watch.ScreenState('idle'), Mock(), Mock())
                self.assertEqual(recovery.has_pending_draft('surface-uuid'), surface == 'neighbor')
            self.assertEqual(self.step(q, [self.draft]), 'draft_changed')
            self.enter.assert_not_called()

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
