"""Observer restart with the same running AGY, on disk and without a real terminal."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
import stat
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_cmux_agy_image as cmux
import test_herdr_agy_image as herdr


BOOT = '11111111-2222-4333-8444-555555555555'
HOSTS = ('herdr', 'cmux')


@contextmanager
def observer(host):
    """Mock Darwin and the UI, but exercise the actual store, ledger and atomic writes."""
    cls = herdr.ImageContinuity if host == 'herdr' else cmux.CmuxImage
    f = cls('runTest')
    root = cmux.ROOT / 'integrations/herdr'
    with patch.dict(sys.modules), patch.object(sys, 'path', [str(root/'guard'), str(root/'runtime')] + sys.path):
        try:
            f.setUp()
            if host == 'herdr':
                c, wire, guard = f.fx, f.fx.w, f.g
                f.inventory, f.sent, f.sign = [c.row], c.sends, f.signature
                f.empty = c.frame
                c.frame = c.frame.replace('>', '> draft')
                c.terminal['tty'] = 'ttys017'
                c.proc['agent_kind'] = None
                c.row['server']['birth'] = [21, 1]
                c.terminal['binding'].update(session=c.ep['session'], server=c.row['server'],
                    workspace_id='wi', tab_id='t1', cmux_workspace_id='w', cmux_surface_id='s')
                f.pty = (dict(c.terminal['binding']), 'ttys017', 1, 2, 3, 3, [1, 2], 5)
            else:
                import ccc_herdr_guard
                c, wire, guard = f, f.wire, f.guard
                wire.atomic = ccc_herdr_guard.atomic
                f.inventory, f.m = [], cmux.agy
            f.client, f.wire, f.current = c, wire, guard
            f.store = c.home / 'herdr-agy-images-v1.json'
            f.ledger = c.home / f.m.LEDGER
            st = c.exe.stat()
            unique = bytes(16) + (12345).to_bytes(8, 'little') + bytes(32)
            f.image = (st.st_dev, st.st_ino, unique, 'a'*40)
            f.boot = f.stack.enter_context(patch.object(f.m, '_image_boot_id', return_value=BOOT))
            yield f
        finally:
            f.doCleanups()


def cycle(f, *, restart=False):
    if restart:
        # Inherit only constructor dependencies. Neither image cache may survive in memory.
        old = f.current
        f.current = SimpleNamespace(**{k: getattr(old, k) for k in (
            'cli', 'scope', 'config', 'process', 'native', 'native_info') if hasattr(old, k)},
            guard_config=deepcopy(old.guard_config))
    snapshot = dict(panel_inventory=f.inventory)
    f.m.step(f.current, snapshot, f.client.home, f.wire)
    return snapshot['agy_524']


def remove_binary(f):
    if f.inventory:
        f.unlink(capture=False)
    else:
        f.deleted = True
        f.exe.unlink()
        f.member['path'] = None
    f.client.frame = f.empty


def receive(f):
    if f.inventory:
        f.client.confirm()
        return
    attempt, = f.m.load(f.ledger)['attempts'].values()
    at = attempt['write_started_at'] + .25
    with f.tr.open('a') as stream:
        print(json.dumps(dict(step_index=11, type='USER_INPUT', source='USER_EXPLICIT', status='DONE',
                              created_at=datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                              content='<USER_REQUEST>\n任务请继续\n</USER_REQUEST>')), file=stream)
    with f.log.open('a') as stream:
        stream.write(f.submit.replace('1215 10:00:00.000000', datetime.fromtimestamp(at).strftime('%m%d %H:%M:%S.%f')))


class Restart(unittest.TestCase):
    def witness(self, f):
        report = cycle(f)
        self.assertEqual(report['panels'][0]['status'], 'draft_or_unknown')
        self.assertEqual(report['image_store']['status'], 'ok')
        self.assertEqual(f.sign.call_count, 1)
        self.assertEqual(stat.S_IMODE(f.store.stat().st_mode), 0o600)
        self.assertTrue(json.loads(f.store.read_bytes()))
        self.assertFalse(f.sent)
        self.assertFalse(f.ledger.exists())

    def round_trip(self, f):
        remove_binary(f)
        for expected in ('submitted', 'pending_no_replay', 'native_received'):
            if expected == 'native_received':
                receive(f)
            report = cycle(f, restart=True)
            self.assertEqual(report['image_store']['status'], 'ok', report)
            self.assertEqual([row['status'] for row in report['panels']], [expected], report)
        f.client.frame = f.empty
        cycle(f, restart=True)
        attempt, = f.m.load(f.ledger)['attempts'].values()
        self.assertEqual(attempt['phase'], 'native_received')
        self.assertEqual(attempt['native']['sid'], f.client.sid)
        self.assertEqual(f.sent, [('agent.prompt', '任务请继续')] if f.inventory else ['任务请继续', 'enter'])

    def test_signed_image_survives_guard_restarts(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                self.witness(f)
                self.round_trip(f)
                self.assertEqual(f.sign.call_count, 1)

    def test_renamed_image_then_deleted(self):
        for host in HOSTS:
            for raced in (False, True):
                with self.subTest(host=host, raced=raced), observer(host) as f:
                    self.witness(f)
                    c = f.client
                    original = str(c.exe)
                    c.exe = c.exe.rename(c.exe.with_name(c.exe.name + '.1700000000000000000.old'))
                    if f.inventory:
                        c.proc['executable'] = str(c.exe)
                    else:
                        f.member['path'] = str(c.exe)
                    # argv[0] and the configured binary still refer to the initial path.
                    if raced:
                        # A failed refresh midway through unlink must not discard the previous proof.
                        with patch.object(f.m, '_image_kernel', side_effect=f.m.Hold('agy_image_unavailable')):
                            cycle(f)
                        if f.inventory:
                            # Observer.process supplies the last attested path to the synthetic terminal.
                            c.proc['executable'] = original
                    else:
                        self.assertEqual(cycle(f)['panels'][0]['status'], 'draft_or_unknown')
                    self.round_trip(f)

    def test_unlinked_cold_start_without_witness(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                remove_binary(f)
                self.assertFalse(f.store.exists())
                cycle(f, restart=True)
                self.assertFalse(f.sent)
                self.assertFalse(f.ledger.exists())

    def test_recheck_after_restart(self):
        for host in HOSTS:
            for change in ('boot', 'birth', 'image', 'policy', 'pty', 'lock', 'draft', 'pause', 'missing'):
                with self.subTest(host=host, change=change), observer(host) as f:
                    self.witness(f)
                    remove_binary(f)
                    c = f.client
                    if change == 'boot':
                        f.boot.return_value = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee'
                    elif change == 'birth':
                        f.birth = [101, 3]
                    elif change == 'image':
                        f.image = f.image[:3] + ('c'*40,)
                    elif change == 'policy':
                        f.current.guard_config['agy_codesign_identifier'] = 'other'
                    elif change == 'pty':
                        if f.inventory:
                            f.pty = f.pty[:-1] + (99,)
                        else:
                            f.tty_device += 1
                    elif change == 'lock':
                        c.lock.rename(c.lock.with_suffix('.previous'))
                        c.lock.touch(mode=0o600)
                        st = c.lock.stat()
                        c.files[c.lock] = dict(device=st.st_dev, inode=st.st_ino)
                    elif change == 'draft':
                        c.frame = c.frame.replace('>', '> draft')
                    elif change == 'pause':
                        path = c.control if f.inventory else c.cfg
                        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), global_paused=True)))
                    elif change == 'missing':
                        f.store.unlink()
                    before = c.frame
                    report = cycle(f, restart=True)
                    self.assertFalse(f.sent, report)
                    self.assertEqual(c.frame, before)
                    self.assertFalse(f.ledger.exists(), report)
                    if change in ('draft', 'pause'):
                        status = 'draft_or_unknown' if change == 'draft' else 'disabled_or_paused'
                        self.assertEqual([row['status'] for row in report['panels']], [status], report)


@unittest.skipIf(sys.platform == 'win32', 'Witness files require POSIX ownership, permission bits and pread')
class WitnessStorage(unittest.TestCase):
    @staticmethod
    def stamp(path):
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns

    def test_new_python_reads_persisted_image_without_writes(self):
        import subprocess
        child = r'''
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import sys
source, directory, boot, host, expected = sys.argv[1:]
spec = importlib.util.spec_from_file_location('cold_observer', source)
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)
a._image_boot_id = lambda: boot
state = Path(directory)
g = SimpleNamespace(guard_config={'agy_binary': str(state/'agy.real')})
h, c = a._read_witnesses(g, state)
if (len(h), len(c)) != ((1, 0) if host == 'herdr' else (0, 1)):
    raise SystemExit(2)
(key, record), = (h or c).items()
if not (isinstance(record['image'][2], bytes) and isinstance(record['pty'], tuple)
        and isinstance(record['store'][1], tuple) and isinstance(record['policy'], tuple)):
    raise SystemExit(3)
if a.digest(a._witness_json(a._witness_row(key, record))) != expected:
    raise SystemExit(4)
'''
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                self.assertEqual(cycle(f)['image_store']['saved'], 1)
                row, = f.m._witness_rows(f.current)
                expected = f.m.digest(f.m._witness_json(row))
                paths = (f.store, f.client.home/f.m._WITNESS_KEY)
                before = [self.stamp(p) for p in paths]
                result = subprocess.run([sys.executable, '-IB', '-c', child, f.m.__file__,
                                         str(f.client.home), BOOT, host, expected], cwd=f.client.home,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=20, check=False)
                self.assertEqual(result.returncode, 0)
                self.assertEqual([self.stamp(p) for p in paths], before)
                self.assertFalse(f.sent)

    def test_damaged_or_untrusted_storage_blocks_import(self):
        import os
        for host in HOSTS:
            for change in ('truncated', 'changed_record', 'file_mode', 'key_mode', 'file_link', 'key_link',
                           'missing_key', 'state_mode'):
                with self.subTest(host=host, change=change), observer(host) as f:
                    self.assertEqual(cycle(f)['image_store']['saved'], 1)
                    remove_binary(f)
                    state = f.client.home
                    key = state/f.m._WITNESS_KEY
                    if change == 'truncated':
                        f.store.write_bytes(b'{')
                    elif change == 'changed_record':
                        data = json.loads(f.store.read_bytes())
                        data['rows'][0]['leader']['pid'] += 1
                        f.store.write_text(json.dumps(data))
                    elif change in ('file_mode', 'key_mode'):
                        (f.store if change == 'file_mode' else key).chmod(0o640)
                    elif change in ('file_link', 'key_link'):
                        os.link(f.store if change == 'file_link' else key, state/'second-link')
                    elif change == 'missing_key':
                        key.unlink()
                    elif change == 'state_mode':
                        state.chmod(0o750)
                    before = self.stamp(f.store)
                    with self.assertRaises((OSError, ValueError)):
                        f.m._read_witnesses(SimpleNamespace(guard_config=f.current.guard_config), state)
                    report = cycle(f, restart=True)
                    self.assertEqual(report['image_store']['status'], 'read_hold')
                    self.assertFalse(f.sent)
                    self.assertFalse(f.ledger.exists())
                    self.assertEqual(self.stamp(f.store), before)
                    if change == 'missing_key':
                        self.assertFalse(key.exists())

    def test_copy_to_other_state_directory_cannot_authorize(self):
        from shutil import copyfile
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                self.assertEqual(cycle(f)['image_store']['saved'], 1)
                remove_binary(f)
                other = f.client.home/'second-state'
                other.mkdir(mode=0o700)
                for src in (f.store, f.client.home/f.m._WITNESS_KEY):
                    target = other/src.name
                    target.touch(mode=0o600)
                    copyfile(src, target)
                fresh = SimpleNamespace(guard_config=f.current.guard_config)
                self.assertEqual(f.m._read_witnesses(fresh, other), ({}, {}))
                f.client.home = other
                cycle(f, restart=True)
                self.assertFalse(f.sent)
                self.assertFalse((other/f.m.LEDGER).exists())

    def test_second_cycle_does_not_rewrite_unchanged_witnesses(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                self.assertEqual(cycle(f)['image_store']['saved'], 1)
                paths = (f.store, f.client.home/f.m._WITNESS_KEY)
                before = [self.stamp(p) for p in paths]
                self.assertEqual(cycle(f)['image_store']['status'], 'ok')
                self.assertEqual([self.stamp(p) for p in paths], before)
                self.assertEqual(f.sign.call_count, 1)
                self.assertFalse(f.sent)

    def test_linked_executable_requires_fresh_signature_on_restart(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                self.assertEqual(cycle(f)['image_store']['saved'], 1)
                self.assertEqual(f.sign.call_count, 1)
                def kernel(pid, *, deleted):
                    if deleted:
                        raise f.m.Hold('agy_image_not_unlinked')
                    return f.image, str(f.client.exe)
                with patch.object(f.m, '_image_kernel', side_effect=kernel):
                    report = cycle(f, restart=True)
                    self.assertEqual(report['image_store']['saved'], 1)
                    self.assertEqual(f.sign.call_count, 2)
                    f.sign.side_effect = f.m.Hold('agy_image_signature')
                    report = cycle(f, restart=True)
                    self.assertEqual(f.sign.call_count, 3)
                    self.assertEqual(report['image_store']['saved'], 0)
                    self.assertFalse(getattr(f.current, '_agy_images', {}))
                    self.assertFalse(getattr(f.current, '_cmux_agy_images', {}))
                self.assertFalse(f.sent)


class TransientWitness(unittest.TestCase):
    def test_first_read_busy_does_not_permanently_lose_unlinked_process(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                linked = cycle(f)['panels'][0]
                self.assertTrue(linked['witness_saved'])
                remove_binary(f)
                with patch.object(f.m, '_image_store', side_effect=OSError('temporarily busy')):
                    report = cycle(f, restart=True)
                self.assertFalse(f.sent)
                self.assertEqual(report['image_store']['pending'], 1)
                self.assertFalse(f.ledger.exists())
                recovered = cycle(f)
                self.assertEqual(recovered['image_store']['pending'], 0)
                row, = recovered['panels']
                self.assertEqual(row['status'], 'submitted')
                self.assertEqual(row['witness_identity'], linked['witness_identity'])
                self.assertTrue(row['witness_saved'])
                self.assertEqual(cycle(f, restart=True)['panels'][0]['status'], 'pending_no_replay')
                self.assertEqual(len(f.sent), 1 if f.inventory else 2)

    def test_witness_write_error_is_visible_and_retried(self):
        for host in HOSTS:
            with self.subTest(host=host), observer(host) as f:
                with patch.object(f.wire, 'atomic', side_effect=OSError('storage unavailable')):
                    held = cycle(f)
                self.assertEqual(held['image_store']['status'], 'write_hold')
                self.assertTrue(held['panels'][0]['attention_required'])
                self.assertFalse(held['panels'][0]['witness_saved'])
                self.assertFalse(f.sent)
                self.assertFalse(f.ledger.exists())
                self.assertTrue(cycle(f)['panels'][0]['witness_saved'])
                remove_binary(f)
                self.assertEqual(cycle(f, restart=True)['panels'][0]['status'], 'submitted')
