"""Exercise the Herdr observer and paired runtime with synthetic process facts."""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


class HerdrNativeArgvTest(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "integrations/herdr"
        modules = patch.dict(sys.modules)
        modules.start()
        self.addCleanup(modules.stop)
        paths = patch.object(sys, "path", [str(root / name) for name in ("runtime", "guard", "observer")] + sys.path)
        paths.start()
        self.addCleanup(paths.stop)
        for name in ("ccc_native_processes", "ccc_herdr_guard", "ccc_herdr_observer",
                     "ccc_public_protection", "ccc_herdr_lifecycle"):
            sys.modules.pop(name, None)
        self.runtime = importlib.import_module("ccc_native_processes")
        self.observer = importlib.import_module("ccc_herdr_observer")
        self.guard = importlib.import_module("ccc_herdr_guard")

    def shared_reader(self, argv_by_pid):
        scope = SimpleNamespace(arguments=lambda pid: (argv_by_pid[pid], {}),
                                birth=lambda pid, codex: (4, 0),
                                scan=lambda: [{"pid": 102, "birth": (3, 0)}])
        native = SimpleNamespace(task_snapshot=lambda path, sid: {"at": 2})
        dependencies = {
            "ccc_codex_queue": native,
            "ccc_guard_scope": scope,
            "ccc_client_thread_observation": SimpleNamespace(read_foreground=None),
            "ccc_request_key_binding": SimpleNamespace(connected_writer=lambda *args: True),
            "ccc_request_observation_policy": SimpleNamespace(request_observation_directory_matches=None),
        }
        sys.modules.pop("ccc_shared_codex_turn", None)
        with patch.dict(sys.modules, dependencies):
            return importlib.import_module("ccc_shared_codex_turn")

    def test_shared_writer_thread_selection(self):
        sid = "00000000-0000-4000-8000-000000000045"
        process = {"birth": (2, 0)}
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            root = home / "sessions"
            root.mkdir()
            lock = home / "thread-writer-locks" / (sid + ".lock")
            rollout = root / ("rollout-" + sid + ".jsonl")
            rollout.write_text(json.dumps({"payload": {"id": sid, "cwd": str(home)}}) + "\n")
            cases = (
                (["-p", "resume", sid], [], [lock], None),
                (["resume", "--model", "exec", sid], [], [lock], sid),
                ([], ["-p", "resume", sid], [lock, rollout], sid),
                ([], ["resume", "--model", "exec", sid], [lock, rollout], None),
            )
            for target_args, sibling_args, files, expected in cases:
                with self.subTest(target=target_args, sibling=sibling_args):
                    reader = self.shared_reader({100: ["codex", *target_args], 102: ["codex", *sibling_args]})
                    with patch.object(reader, "writer_candidates", return_value=[101]), \
                            patch.object(reader, "writer_files", return_value=files), \
                            patch.object(reader, "_pid_cwd", return_value=str(home)):
                        self.assertEqual(reader._unattended_appserver_sid(100, process, root), expected)

    def test_discovery_paths_agree(self):
        kernel = {"agent_kind": "codex", "birth": (1, 2), "pid": 100}
        environment = {"CMUX_SURFACE_ID": "00000000-0000-4000-8000-000000000001",
                       "CMUX_WORKSPACE_ID": "00000000-0000-4000-8000-000000000002"}
        cases = (
            (["-p", "review"], True),
            (["--model", "exec"], True),
            (["--image=review", "resume"], True),
            (["--", "--remote"], True),
            (["-p", "profile", "review"], False),
            (["--remote=http://localhost"], False),
            (["app-server"], False),
        )
        executable = "/bin/codex-aarch64-apple-darwin"
        for args, interactive in cases:
            with self.subTest(args=args):
                argv = [executable, *args]
                row = dict(kernel, remote=("--remote" in argv), backend=False)
                scope = SimpleNamespace(scan=lambda: [row], arguments=lambda pid: (argv, environment),
                                        birth=lambda pid, codex: kernel["birth"])
                native = SimpleNamespace(CODEX_NATIVE_NAMES={Path(executable).name})
                with patch.dict(sys.modules, ccc_guard_scope=scope, ccc_codex_queue=native), \
                        patch.object(self.runtime, "_display_kernel", return_value=kernel), \
                        patch.object(self.runtime, "foreground_generation", return_value=("absent",)):
                    self.assertEqual(self.runtime.display_process(100) is not None, interactive)
                    self.assertEqual(bool(self.runtime.local_processes()), interactive)
                    self.assertEqual(self.observer.interactive_kind(argv, executable) == "codex", interactive)

    def test_resume_identity(self):
        sid = "00000000-0000-4000-8000-000000000045"
        for args, expected in (
            (["-p", "review", "resume", "--model", "exec", sid], sid),
            (["resume", "--", sid], sid),
            (["resume", sid, "--", "--last"], sid),
            (["-p", "resume", sid], None),
            (["--", "resume", sid], None),
            (["fork", sid], None),
            (["resume", "--last", sid], None),
            (["resume", "another-thread"], None),
        ):
            with self.subTest(args=args):
                argv = ["codex", *args]
                self.assertEqual(self.observer.resume_id(argv, "codex"), expected)
                self.assertEqual(self.guard._extract_resume_id(argv, "codex"), expected)
                self.assertEqual(self.shared_reader({})._extract_argv_resume(argv), expected)


if __name__ == "__main__":
    unittest.main()
