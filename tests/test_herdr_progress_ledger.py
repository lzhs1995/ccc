"""Read-only progress must survive normal growth of the Codex input ledger."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


GUARD = Path(__file__).resolve().parents[1] / 'integrations/herdr/guard'
MIB = 1024 * 1024


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, GUARD / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ProgressLedger(unittest.TestCase):
    def setUp(self):
        progress = load_module('ccc_recovery_progress')
        with patch.dict(sys.modules, ccc_recovery_progress=progress):
            self.runtime = load_module('ccc_recovery_progress_runtime')
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.monitor = self.runtime.ProgressMonitor(root.name, lambda pid: None)
        self.file = self.monitor.path
        self.attempt = dict(key='pane', phase='native_received', route='continue', attempted_at=1)
        self.value = dict(schema='herdr-codex-input-ledger-v176', attempts={'a': self.attempt})

    def write(self, size=None, path=None):
        data = json.dumps(self.value).encode()
        target = path or self.file
        with target.open('wb') as stream:
            stream.write(data)
            if size:
                stream.write(b' ' * (size - len(data)))
        target.chmod(0o600)

    def tick(self):
        rows = [dict(agent='codex', key='pane'), dict(agent='claude', key='second')]
        metrics = self.monitor.tick({'agents': rows}, claude_attempts={})
        self.assertEqual(metrics['input_operations'], 0)
        self.assertEqual(metrics['budget_changes'], 0)
        self.assertIs(metrics['business_success_claimed'], False)
        self.assertEqual(rows[1]['native_recovery_progress']['phase'], 'no_original_receipt')
        return metrics, rows[0]['native_recovery_progress']

    def test_normal_ledger_between_old_cap_and_rollover(self):
        self.write(17 * MIB + 1)
        before = self.file.stat()
        metrics, row = self.tick()
        self.assertNotIn('codex_observation_error', metrics)
        self.assertEqual(row['phase'], 'selection_unverified')
        self.assertEqual(row['attempt_id'], 'a')
        self.assertEqual(self.file.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.file.stat().st_size, before.st_size)

    def test_limit_matches_current_request_reader(self):
        self.assertEqual(self.runtime.CODEX_LEDGER_BYTES, 64 * MIB)
        self.write(4096)
        with patch.object(self.runtime, 'CODEX_LEDGER_BYTES', 4096):
            self.assertEqual(self.monitor.ledger(), self.value['attempts'])
            with self.file.open('ab') as stream:
                stream.write(b' ')
            metrics, row = self.tick()
            self.assertEqual(row['phase'], 'pending_original_ledger')
            self.assertIn('codex_observation_error', metrics)

    def test_above_limit_refuses_before_decode(self):
        self.write()
        with self.file.open('ab') as stream:
            stream.truncate(64 * MIB + 1)
        with patch.object(self.runtime.progress, 'decode') as decode:
            with self.assertRaises(ValueError):
                self.monitor.ledger()
            decode.assert_not_called()

    def test_cache_is_reused_but_atomic_replacement_invalidates(self):
        self.write()
        first = self.monitor.ledger()
        self.assertIs(first, self.monitor.ledger())
        replacement = self.file.with_suffix('.next')
        self.value['attempts'] = {'b': self.attempt}
        self.write(path=replacement)
        os.replace(replacement, self.file)
        self.assertEqual(list(self.monitor.ledger()), ['b'])

    def test_replacement_during_parse_cannot_publish_stale_receipt(self):
        self.write()
        replacement = self.file.with_suffix('.next')
        self.value['attempts'] = {'b': self.attempt}
        self.write(path=replacement)
        orig = self.runtime.progress.decode

        def replace(raw):
            os.replace(replacement, self.file)
            return orig(raw)

        with patch.object(self.runtime.progress, 'decode', replace):
            metrics, row = self.tick()
        self.assertEqual(row['phase'], 'pending_original_ledger')
        self.assertIn('codex_observation_error', metrics)
        self.assertEqual(list(self.monitor.ledger()), ['b'])

    def test_wrong_schema_duplicate_keys_and_over_count_are_local_errors(self):
        bad = dict(self.value, schema='unrecognized')
        too_many = dict(self.value, attempts={str(i): self.attempt for i in range(4097)})
        for data in (json.dumps(bad), json.dumps(too_many), '{"a":0,"a":1}'):
            self.file.write_text(data)
            self.file.chmod(0o600)
            metrics, row = self.tick()
            self.assertIn('codex_observation_error', metrics)
            self.assertEqual(row['phase'], 'pending_original_ledger')

    def test_mode_and_symlink_still_refused(self):
        self.write()
        self.file.chmod(0o620)
        with self.assertRaises(ValueError):
            self.monitor.ledger()
        other = self.file.with_suffix('.other')
        self.file.rename(other)
        other.chmod(0o600)
        self.file.symlink_to(other)
        with self.assertRaises(OSError):
            self.monitor.ledger()
