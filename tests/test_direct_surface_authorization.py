"""Registration and supervisor readback for architecture-named native Codex."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import cmux_codex_watch as core
import cmux_supervisor_tui as tui


class DirectSurfaceAuthorizationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name)
        environment = patch.dict(os.environ, {"HOME": str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        self.config = home / "config.json"
        self.config.write_text(json.dumps(core.default_config()))
        self.name = "codex-aarch64-apple-darwin"
        self.binary = home / "official" / self.name
        self.binary.parent.mkdir()
        self.binary.touch(mode=0o700)
        launcher = home / "Library/Application Support/cmux-codex-continue/codex-launcher.json"
        launcher.parent.mkdir(parents=True)
        launcher.write_text(json.dumps({"native_binary": str(self.binary)}))
        self.sid = "00000000-0000-4000-8000-000000000001"
        self.wid = "00000000-0000-4000-8000-000000000002"
        self.client = Mock(spec=["tree", "top", "top_all"])
        self.client.tree.return_value = {"windows": [{"workspaces": [{
            "id": self.wid, "ref": "workspace:3", "panes": [{"id": "pane-id", "ref": "pane:2",
                "surfaces": [{"id": self.sid, "ref": "surface:8", "type": "terminal"}]}]}]}]}
        self.model = tui.SupervisorModel(self.config, client=self.client, janitor=Mock(),
                                        sessions=Mock(), stack=Mock(), collab=Mock())
        self.model.sessions.snapshot.return_value = {}
        self.model.network = Mock()

    def exercise(self, name, path, accepted):
        top = {"windows": [{"workspaces": [{"id": self.wid, "surfaces": [{"kind": "surface",
            "id": self.sid, "ref": "surface:8", "processes": [{"kind": "process", "name": name,
            "path": str(path), "pid": 9123, "pgid": 9123}]}]}]}]}
        self.client.top.return_value = self.client.top_all.return_value = top
        with patch.object(core, "ClaudeHookSettingsManager"), patch.object(core, "CmuxClient", return_value=self.client):
            self.model.refresh(force=True)
            self.assertTrue(self.model.online, self.model.error)
            before, = self.model.candidates
            self.assertEqual(tui.watch_kind(before), "untracked")
            args = ["--config", str(self.config), "track-surface", "surface:8", "--name", "fixture"]
            if accepted:
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    self.assertEqual(core.cli(args), 0)
                self.assertEqual(json.loads(output.getvalue())["surface_id"], self.sid)
            else:
                with self.assertRaisesRegex(RuntimeError, "live codex process"):
                    core.cli(args)
            self.model.refresh(force=True)
        self.assertTrue(self.model.online, self.model.error)
        after, = self.model.candidates
        self.assertEqual(after.record["surface_id"], self.sid)
        self.assertEqual(after.source, "explicit" if accepted else "untracked")
        targets = core.ConfigStore(self.config).load()["targets"]
        self.assertEqual([item["surface_id"] for item in targets], [self.sid] if accepted else [])
        if accepted:
            self.assertEqual(after.agent_kind, "codex")
            self.assertNotEqual(tui.watch_kind(after), "untracked")
        else:
            self.assertNotEqual(after.agent_kind, "codex")

    def register_confirmed_shell(self, final_tree):
        # Use the TUI's confirmed path and the real CLI/config mutator.
        tree = self.client.tree.return_value
        row, = core.main_surface_records(tree)
        candidate = tui.Candidate(row, "untracked", "", "", 0, False, agent_kind="shell")
        self.client.tree.side_effect = [tree, final_tree]

        def run_cli(args):
            self.assertIn("--allow-non-codex", args)
            return core.cli(["--config", str(self.config), *args])

        with patch.object(core, "CmuxClient", return_value=self.client), \
                patch.object(self.model, "run_cli", side_effect=run_cli), \
                contextlib.redirect_stdout(io.StringIO()):
            self.model.mutate_selected(candidate, "add")

    def test_confirmed_shell_rechecks_placement_before_saving(self):
        self.register_confirmed_shell(self.client.tree.return_value)
        self.assertEqual(self.client.tree.call_count, 2)
        self.client.top.assert_not_called()
        target, = core.ConfigStore(self.config).load()["targets"]
        self.assertEqual((target["surface_id"], target["workspace_id"]), (self.sid, self.wid))

    def test_confirmed_shell_lost_or_changed_before_save_leaves_config_untouched(self):
        before = self.config.read_bytes()
        for change in ("closed", "replaced", "duplicate", "window", "workspace", "pane", "type", "dock"):
            with self.subTest(change=change):
                self.config.write_bytes(before)
                tree = copy.deepcopy(self.client.tree.return_value)
                window = tree["windows"][0]
                workspace = window["workspaces"][0]
                pane = workspace["panes"][0]
                surfaces = pane["surfaces"]
                if change == "closed":
                    surfaces.clear()
                elif change == "replaced":
                    surfaces[0]["id"] = "other-uuid"
                elif change == "duplicate":
                    surfaces.append(dict(surfaces[0], ref="surface:9"))
                elif change == "type":
                    surfaces[0]["type"] = "browser"
                elif change == "dock":
                    pane["dock_scope"] = "global"
                else:
                    {"window": window, "workspace": workspace, "pane": pane}[change]["id"] = "other-id"
                with self.assertRaisesRegex(RuntimeError, "surface placement changed"):
                    self.register_confirmed_shell(tree)
                self.assertEqual(self.config.read_bytes(), before)

    def test_official_architecture_name(self):
        self.exercise(self.name, self.binary, True)

    def test_darwin_short_name_with_official_path(self):
        self.exercise(self.name[:15], self.binary, True)

    def test_managed_current_client_after_batch_registration_points_to_older_build(self):
        current = self.binary.parent.parent / "current" / self.name
        current.parent.mkdir()
        current.touch(mode=0o700)
        installed = Path.home() / ".local/bin/codex"
        installed.parent.mkdir(parents=True)
        installed.symlink_to(current)
        self.exercise(self.name[:15], current, True)

    def test_unrelated_plain_codex_is_refused(self):
        unrelated = self.binary.parent / "codex"
        unrelated.touch(mode=0o700)
        self.exercise("codex", unrelated, False)

    def test_helper_is_refused(self):
        helper = self.binary.with_name("codex-helper")
        helper.touch(mode=0o700)
        self.exercise(helper.name, helper, False)

    def test_unrelated_executable_with_same_basename_is_refused(self):
        unrelated = self.binary.parent.parent / "unrelated" / self.name
        unrelated.parent.mkdir()
        unrelated.touch(mode=0o700)
        self.exercise(self.name, unrelated, False)
