"""Read-only local Codex discovery, independent of cmux's GUI process scan.

These short-lived hints never authorize input. The watcher still joins a
current cmux surface/workspace and verifies the original native writer and
failed turn before sending. No shell process or model request is started.
"""
from __future__ import annotations

import threading
import time


_VALUE_OPTIONS = {
    "-c", "--config", "--enable", "--disable", "-i", "--image", "-m", "--model",
    "--local-provider", "-p", "--profile", "-s", "--sandbox", "-C", "--cd",
    "--add-dir", "-a", "--ask-for-approval",
}
_FLAGS = {
    "--strict-config", "--oss", "--approve-for-me", "--dangerously-bypass-approvals-and-sandbox",
    "--dangerously-bypass-hook-trust", "--yolo", "--worktree", "--search", "--no-alt-screen", "--no-daemon",
}
_OTHER_COMMANDS = {
    "agents", "exec", "e", "review", "login", "logout", "mcp", "mcp-server", "plugin",
    "app-server", "remote-control", "app", "completion", "update", "doctor", "sandbox",
    "debug", "apply", "a", "queue", "archive", "delete", "migrate-rollouts", "migrate-nfs-db",
    "unarchive", "cloud", "exec-server", "features", "help",
}


def local_interactive_command(argv):
    """Return the local TUI command and positionals, or None for helpers/unknown syntax."""
    if not argv:
        return None
    command, positionals = "interactive", []
    i = 1
    while i < len(argv):
        arg = argv[i]
        i += 1
        if arg == "--":
            positionals.extend(argv[i:])
            break
        if arg.startswith("-"):
            if (arg in _FLAGS or (command in {"resume", "fork"} and arg in {"--all", "--last"})
                    or (command == "resume" and arg == "--include-non-interactive")):
                continue
            if arg.startswith("--"):
                option, attached, value = arg.partition("=")
            else:
                option, value = arg[:2], arg[2:]
                attached = bool(value)
                value = value.removeprefix("=")
            if option not in _VALUE_OPTIONS:  # Includes remote/help/version and unknown options.
                return None
            if attached:
                if not value:
                    return None
            else:
                if i == len(argv) or argv[i].startswith("-"):
                    return None
                i += 1
                if option in {"-i", "--image"}:
                    # Clap consumes successive filenames only for the detached form.
                    while i < len(argv) and not argv[i].startswith("-"):
                        i += 1
            continue
        if command == "interactive":
            if arg in _OTHER_COMMANDS:
                return None
            if arg in {"resume", "fork"}:
                if positionals:
                    return None
                command = arg
                continue
        positionals.append(arg)
    limit = 1 if command == "interactive" else 2
    return (command, tuple(positionals)) if len(positionals) <= limit else None


def local_processes():
    import ccc_guard_scope as scope

    rows = []
    for row in scope.scan():
        # scan() also labels a literal prompt after "--" as remote. Recheck
        # the current argv below; managed backends are independently excluded.
        if row.get("backend"):
            continue
        try:
            argv, _ = scope.arguments(row["pid"])
        except (OSError, ValueError, RuntimeError):
            continue
        if local_interactive_command(argv) is None or scope.birth(row["pid"], codex=True) != row["birth"]:
            continue
        rows.append(row)
    return rows


class NativeProcessIndex:
    """One independent, bounded refresh; readers only copy an in-memory map."""

    def __init__(self, *, loader=local_processes, clock=time.monotonic, interval=2, max_age=5):
        self.loader, self.clock = loader, clock
        self.interval, self.max_age = interval, max_age
        self._lock = threading.Lock()
        self._snapshot, self._started = None, float("-inf")
        self.stop = threading.Event()
        self.thread = None

    def refresh(self):
        started = self.clock()
        try:
            rows = self.loader()
            groups = {}
            for row in rows:
                sid, wid = row["surface_id"], row["environment_workspace_id"]
                groups.setdefault(sid, []).append((wid, row["pid"]))
            snapshot = {
                sid: {"workspace_id": group[0][0], "agent_kind": "codex",
                      "agent_pids": [group[0][1]], "summary": "local native process hint"}
                for sid, group in groups.items() if len(group) == 1
            }
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            snapshot = None
        with self._lock:
            # Age from the start: a slow/incomplete refresh cannot publish old
            # ownership as fresh when it finally returns.
            self._snapshot, self._started = snapshot, started

    def snapshot(self):
        with self._lock:
            if self._snapshot is None or not 0 <= self.clock() - self._started <= self.max_age:
                return None
            return dict(self._snapshot)

    def lookup(self, target):
        # Single-target checks are frequent while GUI discovery is stalled.
        # Avoid copying the whole fleet map for each original-session check.
        with self._lock:
            if self._snapshot is None or not 0 <= self.clock() - self._started <= self.max_age:
                return None
            row = self._snapshot.get(str(target.get("surface_id")))
            if row and row["workspace_id"] == str(target.get("workspace_id")):
                return dict(row)
        return None

    def start(self):
        def run():
            while not self.stop.is_set():
                self.refresh()
                self.stop.wait(self.interval)
        self.thread = threading.Thread(target=run, name="ccc-native-discovery", daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None:
            self.thread.join(timeout=3)
