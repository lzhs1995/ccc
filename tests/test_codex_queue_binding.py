"""Codex queue edits must use the one key displayed by the current prompt."""
import unittest
from unittest.mock import patch

import ccc_codex_queue as queue
from tests import test_public_cmux_429 as fixtures


ALT = '  alt + up to edit last queued message'
SHIFT = '    ⇧← edit last queued message'
TITLE = '• Queued follow-up inputs'
ENTRY = '  ↳ ' + fixtures.core.MESSAGE


def screen(hint, *, header=TITLE, entry=ENTRY, extra=(), working=False, full=True):
    rows = [header, entry, *extra, hint]
    payload = fixtures.grid_payload(rows, working=working)
    payload['render_grid']['full'] = full
    return payload


class CodexQueueBindingTests(unittest.TestCase):
    def test_single_entry_and_exact_hint(self):
        frames = [
            (screen(SHIFT), 'shift+left'),
            (screen(ALT), 'alt+up'),
            (screen(''), None),
            (screen(SHIFT + '?'), None),
            (screen(SHIFT.replace('⇧←', 'shift+left')), None),
            (screen(SHIFT, header='• Messages to be submitted after next tool call'), None),
            (screen(SHIFT, extra=['    second line']), None),
            (screen(SHIFT, extra=[ENTRY]), None),
            (screen(SHIFT, extra=[ALT]), None),
            (screen(SHIFT, entry='  ↳ user question'), None),
            (screen(SHIFT, full=False), None),
        ]
        for payload, expected in frames:
            grid = fixtures.core.Grid.from_rpc(payload, 'surface-uuid')
            view = queue.queue_frame(grid, *fixtures.core._composer_status(grid), fixtures.core.MESSAGE)
            with self.subTest(rows=grid.lines[:4]):
                self.assertEqual(view.get('edit_key'), expected)
                self.assertEqual(view['editable'], bool(expected))

    def prepare(self, hint):
        case = fixtures.PublicCmuxRetryTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.prepare('queue')
        case.probe.return_value = (0.0, True, {})
        case.client.payload = screen(hint)
        return case

    def test_explicit_shift_left_uses_one_edit(self):
        case = self.prepare(SHIFT)
        case.client.edit_codex_queued_prompt.side_effect = lambda w, s, *, edit_key: case.edit(w, s)
        case.assert_queue_reopens_once()
        case.client.edit_codex_queued_prompt.assert_called_once_with(
            'workspace-uuid', 'surface-uuid', edit_key='shift+left')
        self.assertFalse(case.client.sent)

    def assert_binding_revoked(self, original, changed):
        case = self.prepare(original)
        write = case.recovery.write_attempt

        def replace_hint(key, record):
            write(key, record)
            if record['phase'] == 'editing':
                case.client.payload = screen(changed)

        with patch.object(case.recovery, 'write_attempt', side_effect=replace_hint):
            case.cycle()
            case.cycle()
            case.client.payload = screen(original)
            case.cycle()
        self.assertEqual([r['phase'] for r in case.recovery.attempts.values()], ['draft_changed'])
        case.client.edit_codex_queued_prompt.assert_not_called()
        case.client.send_key.assert_not_called()
        self.assertFalse(case.client.sent)

    def test_changed_shift_hint(self):
        self.assert_binding_revoked(SHIFT, ALT)

    def test_changed_alt_hint(self):
        self.assert_binding_revoked(ALT, SHIFT)

    def test_missing_alt_hint(self):
        self.assert_binding_revoked(ALT, '')

    def test_missing_shift_hint(self):
        self.assert_binding_revoked(SHIFT, '')

    def test_busy_never_edits(self):
        case = self.prepare(SHIFT)
        case.client.payload = screen(SHIFT, working=True)
        case.cycle()
        case.client.edit_codex_queued_prompt.assert_not_called()
        case.client.send_key.assert_not_called()
