"""Install-time trust root for foreground Codex discovery on macOS."""
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


MANAGER = Path(__file__).resolve().parents[1] / 'integrations/herdr/manage.py'
spec = spec_from_file_location('herdr_install', MANAGER)
manage = module_from_spec(spec)
spec.loader.exec_module(manage)
NATIVE = struct.pack('<8I', 0xfeedfacf, 0x0100000c, 0, 2, 0, 0, 0, 0)


class CodexBinaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def file(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o755)
        return path

    def package(self):
        root = self.root / 'node_modules/@openai/codex'
        self.file(root / 'package.json', b'{"name":"@openai/codex","bin":{"codex":"bin/codex.js"}}')
        launcher = self.file(root / 'bin/codex.js', b'#!/usr/bin/env node\nthrow Error("unexpected execution");')
        link = self.root / 'codex'
        link.symlink_to(launcher)
        return root, link

    def resolve_npm(self, launcher):
        with patch.object(manage.sys, 'platform', 'darwin'), patch.object(manage.platform, 'machine', return_value='arm64'):
            return manage.codex_binary(launcher)

    def test_path_symlink_and_homebrew_native(self):
        exe = self.file(self.root / 'Caskroom/codex/1/codex-aarch64-apple-darwin', NATIVE)
        link = self.root / 'codex'
        link.symlink_to(exe)
        with patch.object(manage.shutil, 'which', return_value=str(link)):
            self.assertEqual(manage.codex_binary(None), exe)
        self.assertEqual(manage.codex_binary(link), exe)

    def test_universal_macho(self):
        header = struct.pack('>7I', 0xcafebabe, 1, 0x0100000c, 0, 28, len(NATIVE), 0)
        exe = self.file(self.root / 'codex', header + NATIVE)
        self.assertEqual(manage.codex_binary(exe), exe)

    def test_current_optional_dependency_and_old_in_package_vendor(self):
        root, launcher = self.package()
        for pkg, layout in ((root, 'codex'), (root.parent / 'codex-darwin-arm64', 'bin'),
                            (root / 'node_modules/@openai/codex-darwin-arm64', 'codex')):
            with self.subTest(pkg=pkg, layout=layout):
                if pkg != root:
                    self.file(pkg / 'package.json', b'{"name":"@openai/codex","cpu":["arm64"]}')
                exe = self.file(pkg / 'vendor/aarch64-apple-darwin' / layout / 'codex', NATIVE)
                self.assertEqual(self.resolve_npm(launcher), exe)
                exe.unlink()

    def test_refuse_outside_vendor_or_unrecognized_npm_package(self):
        root, launcher = self.package()
        external = self.file(self.root / 'external/codex', NATIVE)
        link = root / 'vendor/aarch64-apple-darwin/bin/codex'
        link.parent.mkdir(parents=True)
        link.symlink_to(external)
        with self.assertRaises(ValueError):
            self.resolve_npm(launcher)
        link.unlink()
        self.file(link, NATIVE)
        (root / 'package.json').write_bytes(b'{"name":"another-package","bin":{"codex":"bin/codex.js"}}')
        with self.assertRaises(ValueError):
            self.resolve_npm(launcher)

    def test_skip_unknown_or_missing_on_path_and_reject_explicit(self):
        for data in (b'#!/bin/sh\nexit 0\n', b'\xcf\xfa\xed\xfe', NATIVE[:12] + b'\x06' + NATIVE[13:]):
            exe = self.file(self.root / 'codex', data)
            with patch.object(manage.shutil, 'which', return_value=str(exe)):
                self.assertIsNone(manage.codex_binary(None))
            with self.assertRaisesRegex(ValueError, 'native Codex executable'):
                manage.codex_binary(exe)
        with patch.object(manage.shutil, 'which', return_value=None):
            self.assertIsNone(manage.codex_binary(None))

    def test_malformed_package_metadata_does_not_break_path_autodetection(self):
        root, launcher = self.package()
        for value in ({'bin': {'codex': []}}, {'bin': {}}, {'bin': None}):
            (root / 'package.json').write_text(json.dumps(dict(name='@openai/codex', **value)))
            with patch.object(manage.shutil, 'which', return_value=str(launcher)):
                self.assertIsNone(manage.codex_binary(None))

    @unittest.skipUnless(sys.platform == 'darwin', 'Darwin native process reader')
    def test_install_persists_native_target_and_reports_it(self):
        exe = self.file(self.root / 'codex', NATIVE)
        instance = self.root / 'instance'
        run = subprocess.run([sys.executable, '-B', str(MANAGER), 'install', '--instance', str(instance),
                              '--herdr', '/usr/bin/false', '--cmux', '/usr/bin/false',
                              '--codex', str(exe), '--discovery-root', str(self.root)], capture_output=True,
                             text=True, timeout=45)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = json.loads(run.stdout.splitlines()[-1])
        config = json.loads((instance / 'guard' / result['release'] / 'guard-config.json').read_bytes())
        self.assertEqual(result['codex_binary'], str(exe))
        self.assertEqual(config['codex_binary'], str(exe))


if __name__ == '__main__':
    unittest.main()
