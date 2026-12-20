"""Isolated AGY image-continuity checks. All Herdr transports use synthetic peers."""
from contextlib import ExitStack
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch


def _fixtures():
    source = Path(__file__).with_name('test_herdr_agy.py')
    spec = importlib.util.spec_from_file_location('_image_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ImageContinuity(unittest.TestCase):
    def setUp(self):
        self.fx = case = _fixtures().Agy524('test_once_then_receipt')
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.m, self.g = case.m, case.g
        self.g.native = object()
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.image = (11, 22, b'image', 'a' * 40)
        self.birth = [100, 2]
        self.g.scope = SimpleNamespace(birth=lambda pid: self.birth,
                                       arguments=lambda pid: (case.argv, {}))
        self.g.native_info = lambda pid: SimpleNamespace(pid=pid, ids=[os.geteuid()], start_sec=100,
                start_usec=2, ppid=3, misc=[0, 731, 0, 123, 731])
        self.g.process = lambda pid: dict(case.proc, pgid=731, argv=case.argv)
        case.row['reported_agent'] = 'agy'
        self.pty = (dict(case.terminal['binding']), 'fixture', 1, 2, 3, 4, [1, 2], 5)
        self.kernel = self.stack.enter_context(patch.object(self.m, '_image_kernel',
            side_effect=lambda pid, deleted: (self.image, None if deleted else str(case.exe))))
        self.terminal = self.stack.enter_context(patch.object(self.m, '_image_terminal',
                                                            side_effect=lambda *args: self.pty))
        self.signature = self.stack.enter_context(patch.object(self.m, '_image_signature'))

    def tick(self):
        snapshot = dict(panel_inventory=[self.fx.row])
        self.m.step(self.g, snapshot, self.fx.home, self.fx.w)
        result, = snapshot['agy_524']['panels']
        return result['status']

    def unlink(self, *, capture=True):
        case = self.fx
        if capture:
            frame = case.frame
            case.frame = frame.replace('>', '> draft')
            self.assertEqual(self.tick(), 'draft_or_unknown')
            case.frame = frame
            self.assertEqual(len(self.g._agy_images), 1)
            self.assertEqual(self.signature.call_count, 1)
        case.exe.unlink()
        case.row['native_terminal_observation'] = dict(phase='unknown',
            reason='native executable path unavailable')
        self.g.process = lambda pid: self.fail('original process reader must stay isolated')

    def test_observer_restart_unlinked_alert_does_not_authorize_input(self):
        self.unlink()
        self.g._agy_images.clear()
        snapshot = dict(panel_inventory=[self.fx.row])
        self.m.step(self.g, snapshot, self.fx.home, self.fx.w)
        report = snapshot['agy_524']
        row, = report['panels']
        self.assertEqual(row['status'], 'no_verified_foreground')
        self.assertEqual(row['image_continuity'], 'no_cached_witness')
        self.assertTrue(row['attention_required'])
        self.assertEqual(report['attention_required'], 1)
        self.assertEqual(report['unverified_foregrounds'], 1)
        self.assertFalse(self.fx.sends)
        self.assertFalse((self.fx.home / self.m.LEDGER).exists())

    def test_unverified_is_distinct_from_relay_and_busy(self):
        report = dict(panels=[dict(status='no_verified_foreground') for _ in range(10)]
                      + [dict(status='busy_or_dialog', image_continuity='attested') for _ in range(3)])
        self.m._coverage_attention(report)
        self.assertEqual(report['unverified_foregrounds'], 10)
        self.assertEqual(report['attention_required'], 10)
        report['panels'].extend([dict(status='agy_image_generation'), dict(status='relay_route_denied'),
                                 dict(status='relay_already_recorded'), dict(status='consecutive_524_backoff'),
                                 dict(status='no_latest_error_id', image_continuity='not_attested'),
                                 dict(status='busy_or_dialog', image_continuity='verified_unlinked')])
        self.m._coverage_attention(report)
        self.assertEqual(report['unverified_foregrounds'], 11)
        self.assertEqual(report['attention_required'], 13)

    def test_inline_signature_requirement_and_running_hash(self):
        # codesign interprets a requirement without a leading '=' as a filename.
        self.stack.close()
        exe = self.fx.exe
        stat = exe.stat()
        image = (stat.st_dev, stat.st_ino, b'identity', '9'*40)
        def run(args, **kwargs):
            if '--verify' in args:
                self.assertTrue(args[args.index('-R')+1].startswith('=anchor apple generic and '))
                return SimpleNamespace(returncode=0)
            return SimpleNamespace(returncode=0, stderr=b'CDHash=' + b'9'*40 + bytes([10]))
        with patch.object(self.m.subprocess, 'run', side_effect=run):
            self.m._image_signature(self.g, exe, image)
            with self.assertRaisesRegex(self.m.Hold, 'agy_image_signature'):
                self.m._image_signature(self.g, exe, image[:3]+('3'*40,))

    def test_original_signed_process_once_then_receipt(self):
        self.unlink()
        self.assertEqual(self.tick(), 'submitted')
        self.assertEqual(self.tick(), 'pending_no_replay')
        self.fx.confirm()
        self.assertEqual(self.tick(), 'native_received')
        self.assertEqual(self.fx.sends, [('agent.prompt', self.m.PROMPT)])
        self.assertEqual(self.fx.row['native_terminal_observation']['phase'], 'unknown')

    def test_legacy_ledger_has_no_signature_authority(self):
        self.unlink(capture=False)
        self.assertEqual(self.tick(), 'no_verified_foreground')
        self.assertFalse(self.fx.sends)

    def test_failed_signature_even_for_configured_pin(self):
        self.signature.side_effect = self.m.Hold('agy_image_signature')
        with self.assertRaisesRegex(self.m.Hold, 'agy_image_signature'):
            self.m._remember_image(self.g, self.fx.row, self.fx.w)
        self.unlink(capture=False)
        self.assertEqual(self.tick(), 'no_verified_foreground')
        self.assertFalse(self.fx.sends)

    def test_kernel_pins_and_missing_path_reason(self):
        self.unlink()
        orig = self.image
        for field in range(4):
            self.image = orig[:field] + ('changed',) + orig[field+1:]
            self.assertEqual(self.tick(), 'agy_image_changed')
        self.image = orig
        self.birth = [100, 3]
        self.assertEqual(self.tick(), 'agy_image_generation')
        self.birth = [100, 2]
        self.fx.argv.append('--changed')
        self.assertEqual(self.tick(), 'agy_image_generation')
        self.fx.argv.pop()
        self.fx.row['native_terminal_observation']['reason'] = 'placement_changed'
        self.assertEqual(self.tick(), 'no_verified_foreground')
        self.assertFalse(self.fx.sends)

    def test_reject_unbound_panel_or_pty(self):
        self.unlink()
        self.fx.row['key'] += 'X'
        self.assertEqual(self.tick(), 'no_verified_foreground')
        self.fx.row['key'] = self.fx.row['key'][:-1]
        self.pty = self.pty[:-1] + (31,)
        self.assertEqual(self.tick(), 'agy_image_placement')
        self.assertFalse(self.fx.sends)

    def test_lock_log_and_transcript_rotation_or_rewrite(self):
        self.unlink()
        for path in (self.fx.lock, self.fx.log, self.fx.transcript):
            rotated = path.with_name(path.name+'.saved')
            path.rename(rotated)
            path.write_bytes(rotated.read_bytes())
            self.assertEqual(self.tick(), 'agy_image_store')
            rotated.replace(path)
        self.fx.transcript.write_text(json.dumps(dict(step_index=9, type='GENERIC'))+'\n')
        self.assertEqual(self.tick(), 'agy_image_anchor')
        self.assertFalse(self.fx.sends)

    def test_no_extra_lock_and_no_draft_submission(self):
        self.unlink()
        extra = self.fx.lock.with_name('other.lock')
        self.fx.files[extra] = dict(device=1, inode=2)
        self.assertNotEqual(self.tick(), 'submitted')
        self.fx.files.pop(extra)
        self.fx.frame = self.fx.frame.replace('>', '> draft')
        self.assertEqual(self.tick(), 'draft_or_unknown')
        self.assertFalse(self.fx.sends)

    def test_image_rechecked_inside_write(self):
        self.unlink()
        original = self.fx.w.request
        def call(ep, server, method, *args, **kwargs):
            if method == 'agent.prompt':
                self.image = (0, 0, b'new', 'f' * 40)
            return original(ep, server, method, *args, **kwargs)
        with patch.object(self.fx.w, 'request', call):
            self.assertEqual(self.tick(), 'agy_image_changed')
        self.assertFalse(self.fx.sends)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('clang') and shutil.which('codesign'),
                         'Darwin linker and code signing tools required')
    def test_real_darwin_image_without_lc_uuid(self):
        # The kernel may report an all-zero UUID for a valid executable.
        self.stack.close()
        target = self.fx.home / 'no-uuid'
        helper = b'extern int getchar(void); int main(void) { getchar(); return 0; }\n'
        subprocess.run(['clang', '-x', 'c', '-', '-Wl,-no_uuid', '-o', str(target)],
                       input=helper, check=True, timeout=30)
        subprocess.run(['codesign', '--force', '--sign', '-', str(target)],
                       check=True, capture_output=True, timeout=15)
        with subprocess.Popen([str(target)], stdin=subprocess.PIPE) as child:
            before, path = self.m._image_kernel(child.pid, deleted=False)
            self.assertEqual(path, str(target))
            self.assertEqual(before[:2], (target.stat().st_dev, target.stat().st_ino))
            self.assertEqual(before[2][:16], bytes(16))
            self.assertTrue(any(before[2][16:24]))
            self.assertTrue(any(bytes.fromhex(before[3])))
            with self.assertRaises(self.m.Hold):
                self.m._image_kernel(child.pid, deleted=True)
            target.unlink()
            self.assertEqual(self.m._image_kernel(child.pid, deleted=True), (before, None))
            with self.assertRaises(self.m.Hold):
                self.m._image_kernel(child.pid, deleted=False)

    @unittest.skipUnless(sys.platform == 'darwin' and shutil.which('rg'), 'Darwin isolated process probe')
    def test_real_darwin_unlinked_vnode(self):
        # A harmless local helper receives no data. This tests only the kernel evidence.
        source = Path(shutil.which('rg')).resolve()
        if source.stat().st_size > 16 * 1024 * 1024:
            self.skipTest('local helper is too large')
        target = self.fx.home / 'image-fixture'
        shutil.copy(source, target)
        self.stack.close()
        with subprocess.Popen([str(target), 'fixture', '-'], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            before, path = self.m._image_kernel(child.pid, deleted=False)
            self.assertEqual(path, str(target))
            self.assertEqual(before[:2], (target.stat().st_dev, target.stat().st_ino))
            with self.assertRaises(self.m.Hold):
                self.m._image_kernel(child.pid, deleted=True)
            target.unlink()
            self.assertEqual(self.m._image_kernel(child.pid, deleted=True), (before, None))


if __name__ == '__main__':
    unittest.main()
