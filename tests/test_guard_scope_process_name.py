import ctypes
from pathlib import Path
import unittest
from unittest.mock import patch

import ccc_codex_queue as queue
import ccc_guard_scope as scope


class GuardScopeProcessNameTests(unittest.TestCase):
    def test_original_application_process_identity(self):
        pid = 4321
        trusted = '/fixture/codex-aarch64-apple-darwin'
        surface = '10000000-0000-4000-8000-000000000001'
        workspace = '10000000-0000-4000-8000-000000000002'
        args = [trusted, 'resume']
        env = {'CMUX_SURFACE_ID': surface, 'CMUX_WORKSPACE_ID': workspace}
        for name, actual, allowed in (
                (b'codex', '/fixture/codex', True),
                (b'codex-aarch64-a', trusted, True),
                (b'codex-aarch64-a', '/elsewhere/' + Path(trusted).name, False),
                (b'codex-aarch64-a', None, False),
                (b'zsh', '/bin/zsh', False)):
            def pidinfo(target, flavor, arg, buffer, size):
                info = ctypes.cast(buffer, ctypes.POINTER(queue._BsdInfo)).contents
                info.pid, info.name = target, name
                info.start_sec, info.start_usec = 123, 456
                return size

            def pidpath(target, buffer, size):
                self.assertEqual(target, pid)
                if actual is None:
                    return 0
                buffer.value = actual.encode()
                return len(buffer.value)

            with (self.subTest(name=name, actual=actual),
                  patch.object(queue, '_proc_pidinfo', side_effect=pidinfo),
                  patch.object(queue, '_proc_pidpath', side_effect=pidpath, create=True),
                  patch('ccc_batch_guard.native_binary', return_value=trusted),
                  patch.object(scope, 'arguments', return_value=(args, env))):
                record = scope.process(pid)
                self.assertEqual(record is not None, allowed)
                self.assertEqual(queue.codex_process_starts([pid]), {pid: 123} if allowed else {})
                if allowed:
                    self.assertEqual((record['pid'], record['birth'], record['surface_id']),
                                     (pid, [123, 456], surface))
