import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
HERDR_GUARD = REPO_ROOT / "integrations" / "herdr" / "guard"
HERDR_RUNTIME = REPO_ROOT / "integrations" / "herdr" / "runtime"

watch = None
protocol = None
dispatch = None
provider_evidence = None
life = None
herdr_guard = None
herdr_codex = None
prod187 = None


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(epoch))


def _jsonl_records(lines_dicts):
    raw = b"".join((json.dumps(d, ensure_ascii=False) + "\n").encode("utf-8") for d in lines_dicts)
    boundary = {
        "offset_bytes": 0,
        "bytes_read": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "stat": [1, 1, len(raw), 1, 1],
    }
    return provider_evidence._records(raw, boundary)


def _make_grid(lines, columns: int, cursor_row: int):
    spans = tuple(
        watch.Span(row=idx, column=0, cell_width=len(ln), style_id=0, text=ln)
        for idx, ln in enumerate(lines)
    )
    return watch.Grid(
        rows=len(lines),
        columns=columns,
        spans=spans,
        styles={0: {"faint": False}},
        cursor=watch.Cursor(row=cursor_row, column=2, visible=False),
        lines=tuple(lines),
        raw={},
    )


class ContinuationHardeningV031Tests(unittest.TestCase):
    def setUp(self):
        global watch, protocol, dispatch, provider_evidence, life, herdr_guard, herdr_codex, prod187
        self._orig_path = list(sys.path)
        self._orig_modules = dict(sys.modules)
        for name in list(sys.modules):
            if name.startswith(("ccc_", "claude_", "cmux_")):
                sys.modules.pop(name, None)
        for _p in (str(REPO_ROOT), str(HERDR_GUARD), str(HERDR_RUNTIME)):
            if _p not in sys.path:
                sys.path.insert(0, _p)
        import cmux_codex_watch as _watch
        import claude_ccc_protocol as _protocol
        import claude_dispatch_recovery as _dispatch
        import claude_provider_native_evidence as _provider_evidence
        import ccc_herdr_lifecycle as _life
        import ccc_herdr_guard as _herdr_guard
        import ccc_herdr_codex as _herdr_codex
        import ccc_herdr_production187 as _prod187
        watch = _watch
        protocol = _protocol
        dispatch = _dispatch
        provider_evidence = _provider_evidence
        life = _life
        herdr_guard = _herdr_guard
        herdr_codex = _herdr_codex
        prod187 = _prod187

    def tearDown(self):
        sys.path[:] = self._orig_path
        for name in list(sys.modules):
            if name not in self._orig_modules:
                sys.modules.pop(name, None)
        sys.modules.update(self._orig_modules)

    def test_claude_2_1_303_composer_box_with_cjk_session_title_verified_in_cmux_and_herdr(self):
        # CJK title: 9 CJK chars (width 18, len 9) + ASCII; total display columns must match lower bare rule.
        title = "Antigravity Tools 账号导入与 agy-us3 出口锁定"
        title_cols = sum(2 if "\u4e00" <= c <= "\u9fff" else 1 for c in title)
        total_cols = 120
        prefix_dashes = total_cols - title_cols - 3  # " " + title + " ─"
        upper = ("─" * prefix_dashes) + f" {title} ─"
        lower = "─" * total_cols
        self.assertNotEqual(len(upper), len(lower))

        lines = [
            "⏺ Previous reply text",
            upper,
            "❯\xa0",
            lower,
            "  [Opus 5.5] │ tasks/demo │ ⏱ 1h",
        ]
        box = watch._claude_composer_box(lines)
        self.assertEqual(box, (1, 3))

        grid = _make_grid(lines, total_cols, cursor_row=2)
        state, _ = watch._claude_composer_state(grid)
        self.assertEqual(state, "empty")

        # Pasted fake prompt or mismatched lower border width must NOT verify as empty box
        bad_lines = [
            "⏺ Previous reply text",
            upper,
            "❯\xa0",
            "─" * (total_cols - 5),
        ]
        self.assertIsNone(watch._claude_composer_box(bad_lines))

        # Herdr composer_state must also recognize session-titled upper borders
        herdr_screen = "\n".join(lines)
        self.assertEqual(life.composer_state(herdr_screen, "claude"), "empty")
        herdr_draft_screen = "\n".join([lines[0], upper, "❯ 正在输入草稿", lower])
        self.assertEqual(life.composer_state(herdr_draft_screen, "claude"), "draft")

    def test_herdr_lifecycle_terminal_record_interleaved_display_metadata_and_away_summary_variants(self):
        sid = str(uuid.uuid4())
        msg_uuid = str(uuid.uuid4())
        att1_uuid = str(uuid.uuid4())
        att2_uuid = str(uuid.uuid4())
        sum_uuid = str(uuid.uuid4())
        dur_uuid = str(uuid.uuid4())
        away_uuid = str(uuid.uuid4())
        now = time.time() - 30.0

        # Case 1: Stop with DISPLAY_METADATA interleaved between attachments & stop_hook_summary + away_summary with slug
        rows_stop = [
            {
                "type": "assistant", "isSidechain": False, "sessionId": sid,
                "uuid": msg_uuid, "parentUuid": None, "timestamp": _iso(now),
                "version": "2.1.304", "cwd": "/tmp/demo", "userType": "external", "entrypoint": "cli",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "阶段一处理中"}]},
            },
            {
                "type": "attachment", "isSidechain": False, "sessionId": sid,
                "uuid": att1_uuid, "parentUuid": msg_uuid, "timestamp": _iso(now + 0.1),
                "attachment": {"type": "hook_success", "hookEvent": "Stop", "exitCode": 0, "toolUseID": "t1"},
            },
            {"type": "last-prompt", "sessionId": sid, "leafUuid": att2_uuid, "lastPrompt": "请继续"},
            {"type": "ai-title", "sessionId": sid, "aiTitle": "测试会话标题"},
            {"type": "mode", "sessionId": sid, "mode": "normal"},
            {"type": "permission-mode", "sessionId": sid, "permissionMode": "bypassPermissions"},
            {"type": "atis-latch", "sessionId": sid, "atis": ""},
            {
                "type": "attachment", "isSidechain": False, "sessionId": sid,
                "uuid": att2_uuid, "parentUuid": att1_uuid, "timestamp": _iso(now + 0.2),
                "attachment": {"type": "hook_success", "hookEvent": "Stop", "exitCode": 0, "toolUseID": "t1"},
            },
            {
                "type": "pr-link", "sessionId": sid, "prNumber": 63,
                "prRepository": "owner/repo", "prUrl": "https://github.com/owner/repo/pull/63",
                "timestamp": _iso(now + 0.25),
            },
            {
                "type": "system", "subtype": "stop_hook_summary", "isSidechain": False, "sessionId": sid,
                "uuid": sum_uuid, "parentUuid": att2_uuid, "timestamp": _iso(now + 0.3),
                "preventedContinuation": False, "hookErrors": [], "stopReason": "", "hookAdditionalContext": [],
                "toolUseID": "t1",
            },
            {
                "type": "system", "subtype": "turn_duration", "isSidechain": False, "sessionId": sid,
                "uuid": dur_uuid, "parentUuid": sum_uuid, "timestamp": _iso(now + 0.4),
            },
            {
                "type": "system", "subtype": "away_summary", "isSidechain": False, "isMeta": False,
                "sessionId": sid, "uuid": away_uuid, "parentUuid": dur_uuid, "timestamp": _iso(now + 5.0),
                "content": "我们在推进升级", "version": "2.1.304", "cwd": "/tmp/demo",
                "userType": "external", "entrypoint": "cli", "gitBranch": "main", "slug": "hidden-zooming-aurora",
            },
        ]
        event_stop = {"event_name": "Stop", "session_id": sid}
        msg, _, _, trailing = life.terminal_record(_jsonl_records(rows_stop), event_stop)
        self.assertEqual(msg["uuid"], msg_uuid)
        self.assertGreaterEqual(len(trailing), 8)

        # Case 2: StopFailure followed by turn_duration + file-history-snapshot + away_summary (no stop_hook_summary)
        err_uuid = str(uuid.uuid4())
        err_dur_uuid = str(uuid.uuid4())
        err_away_uuid = str(uuid.uuid4())
        rows_fail = [
            {
                "type": "assistant", "isSidechain": False, "isApiErrorMessage": True,
                "error": "rate_limit", "apiErrorStatus": 429, "sessionId": sid,
                "uuid": err_uuid, "parentUuid": None, "timestamp": _iso(now),
                "version": "2.1.303", "cwd": "/tmp/demo", "userType": "external", "entrypoint": "cli",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "API Error: 429 rate limit"}]},
            },
            {
                "type": "system", "subtype": "turn_duration", "isSidechain": False, "sessionId": sid,
                "uuid": err_dur_uuid, "parentUuid": err_uuid, "timestamp": _iso(now + 0.1),
            },
            {
                "type": "file-history-snapshot", "isSnapshotUpdate": False,
                "messageId": err_uuid, "snapshot": {"messageId": err_uuid, "trackedFileBackups": {}},
            },
            {
                "type": "system", "subtype": "away_summary", "isSidechain": False, "isMeta": False,
                "sessionId": sid, "uuid": err_away_uuid, "parentUuid": err_dur_uuid, "timestamp": _iso(now + 10.0),
                "content": "我们在等待限流恢复", "version": "2.1.303", "cwd": "/tmp/demo",
                "userType": "external", "entrypoint": "cli", "gitBranch": "main", "slug": "calm-river",
            },
        ]
        event_fail = {"event_name": "StopFailure", "session_id": sid}
        fmsg, _, _, _ = life.terminal_record(_jsonl_records(rows_fail), event_fail)
        self.assertEqual(fmsg["uuid"], err_uuid)

    def test_outer_cmux_stop_failure_with_recap_and_display_metadata_recognized(self):
        # 1. Screen _claude_current_error when ※ recap sits below API Error
        lines = [
            "⏺ API Error: Request rejected (429) · Gateway: Upstream rate limit exceeded, please retry later",
            "",
            "* Churned for 10m 0s · done 7:21 AM",
            "",
            "※ recap: 我们在做升级，下一步是核对目标文件。",
            "  (disable recaps in /config)",
            "─" * 100,
            "❯\xa0",
            "─" * 100,
        ]
        grid = _make_grid(lines, 100, cursor_row=7)
        err = watch._claude_current_error(grid, 7)
        self.assertIsNotNone(err)
        self.assertEqual(err["error_kind"], "claude_429")

        # 1b. Screenshot 11:40 AM: "● Please run /login · API Error: 403 ..." + "* Cogitated for 12m 31s · done 11:40 AM" + recap
        lines_403 = [
            "● Please run /login · API Error: 403 Station: No active subscription found for this group",
            "",
            "* Cogitated for 12m 31s · done 11:40 AM",
            "",
            "※ recap: 我们在推进升级，下一步是在根目录定位文件。",
            "  (disable recaps in /config)",
            "─" * 100,
            "❯\xa0",
            "─" * 100,
        ]
        err_403 = watch._claude_current_error(_make_grid(lines_403, 100, cursor_row=7), 7)
        self.assertIsNotNone(err_403)
        self.assertIn(err_403["error_kind"], {"claude_auth", "claude_billing"})

        # 1c. Screenshot active client retry countdown "* API error · Retrying in 24s · attempt 1/10" holds send in both cmux & Herdr
        retry_screen = "\n".join([
            "❯ 请继续",
            "",
            "* API error · Retrying in 24s · attempt 1/10",
            "",
            "─" * 100,
            "❯\xa0",
            "─" * 100,
        ])
        self.assertEqual(life.screen_guard(retry_screen), "client_working_or_reconnecting")
        self.assertEqual(watch._claude_native_activity(retry_screen.splitlines(), 5), "retry")

        # 2. claude_provider_native_evidence.read_evidence with trailing turn_duration + away_summary + display metadata
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            proj_dir = base / "projects" / "demo"
            proj_dir.mkdir(parents=True)
            sid = str(uuid.uuid4())
            tpath = proj_dir / f"{sid}.jsonl"
            hook_path = base / "claude-events.jsonl"
            now = time.time() - 20.0
            err_text = "API Error: Request rejected (429) · Upstream rate limit exceeded"
            err_uuid = str(uuid.uuid4())
            dur_uuid = str(uuid.uuid4())
            away_uuid = str(uuid.uuid4())
            native_rows = [
                {
                    "type": "assistant", "isSidechain": False, "isApiErrorMessage": True,
                    "error": "rate_limit", "apiErrorStatus": 429, "sessionId": sid,
                    "uuid": err_uuid, "parentUuid": None, "timestamp": _iso(now),
                    "version": "2.1.303", "cwd": "/tmp", "userType": "external", "entrypoint": "cli",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": err_text}]},
                },
                {
                    "type": "system", "subtype": "turn_duration", "isSidechain": False, "isMeta": False,
                    "sessionId": sid, "uuid": dur_uuid, "parentUuid": err_uuid, "timestamp": _iso(now + 0.05),
                    "durationMs": 1200, "messageCount": 4, "version": "2.1.303", "cwd": "/tmp",
                    "userType": "external", "entrypoint": "cli", "gitBranch": "main", "slug": "demo-slug",
                },
                {
                    "type": "file-history-snapshot", "isSnapshotUpdate": False,
                    "messageId": err_uuid, "snapshot": {},
                },
                {
                    "type": "system", "subtype": "away_summary", "isSidechain": False, "isMeta": False,
                    "sessionId": sid, "uuid": away_uuid, "parentUuid": dur_uuid, "timestamp": _iso(now + 8.0),
                    "content": "recap summary", "version": "2.1.303", "cwd": "/tmp",
                    "userType": "external", "entrypoint": "cli", "gitBranch": "main", "slug": "demo-slug",
                },
                {"type": "mode", "sessionId": sid, "mode": "normal"},
            ]
            tpath.write_text("".join(json.dumps(r) + "\n" for r in native_rows), encoding="utf-8")
            os.chmod(tpath, 0o600)

            cls = protocol.classify_stop_failure("rate_limit", err_text)
            source_event = {
                "version": 1, "event_id": "evt-429", "created_at": now + 0.1,
                "event_name": "StopFailure", "session_id": sid,
                "transcript_id": dispatch.digest(str(tpath)),
                "surface_id": "SURFACE-1", "workspace_id": "WS-1",
                "agent_pid": 4321, "process_generation": "4321:100",
                "completed": False, "message_hash": dispatch.digest(err_text),
                **cls,
            }
            hook_path.write_text(json.dumps(source_event) + "\n", encoding="utf-8")
            os.chmod(hook_path, 0o600)
            binding = {
                "surface_id": "SURFACE-1", "workspace_id": "WS-1", "session_id": sid,
                "agent_pid": 4321, "process_generation": "4321:100",
                "started_epoch": now - 100.0, "turn_started_at": now - 10.0,
            }
            failure = {**cls, "screen_fingerprint": "fp1"}
            with mock.patch.object(dispatch, "PROJECTS_DIR", base / "projects"):
                proof = provider_evidence.read_evidence(
                    source_event=source_event, hook_journal_path=hook_path,
                    binding=binding, failure=failure,
                )
            self.assertEqual(proof["native_error_uuid"], err_uuid)
            self.assertEqual(proof["error_kind"], "claude_429")

    def test_claude_queue_operation_remove_absorbed_mid_turn_and_paired_queued_command(self):
        sid = str(uuid.uuid4())
        payload = "[DELTA:TASK-1 FROM:peer MODE:pipeline] update"
        rows = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "sessionId": sid, "content": payload},
            {
                "type": "attachment", "sessionId": sid, "isSidechain": False,
                "attachment": {"type": "queued_command", "prompt": payload},
            },
            {
                "type": "queue-operation", "operation": "remove", "sessionId": sid,
                "content": payload, "reason": "absorbed_mid_turn",
            },
        ])
        provider_evidence._unresolved_queue(rows, sid)

        # Out-of-order flush where queued_command attachment is written AFTER queue-operation remove
        rows_post_remove = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "sessionId": sid, "content": payload},
            {
                "type": "queue-operation", "operation": "remove", "sessionId": sid,
                "content": payload, "reason": "absorbed_mid_turn",
                "commandUuid": "cmd-1", "deliveryId": "del-1",
            },
            {
                "type": "attachment", "sessionId": sid, "isSidechain": False,
                "attachment": {
                    "type": "queued_command", "prompt": payload,
                    "source_uuid": "cmd-1", "delivery_id": "del-1",
                },
            },
        ])
        provider_evidence._unresolved_queue(rows_post_remove, sid)

        # file-history-delta accepted in display_metadata
        delta_rows = _jsonl_records([
            {
                "type": "file-history-delta",
                "backup": {}, "messageId": "m1", "snapshotMessageId": "s1",
                "timestamp": _iso(time.time()), "trackingPath": "/tmp/a.py",
            }
        ])
        life.display_metadata(delta_rows, sid, {str(uuid.uuid4())})

        # Unresolved enqueue without remove or user consumption MUST still fail closed
        unresolved = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "sessionId": sid, "content": "still-queued"},
        ])
        with self.assertRaisesRegex(ValueError, "unresolved queued input"):
            provider_evidence._unresolved_queue(unresolved, sid)

    def test_herdr_claude_orphaned_prewrite_intent_and_superseded_turn_unblock_pane(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            state = base / "state"
            state.mkdir()
            tpath = base / "transcript.jsonl"
            sid = str(uuid.uuid4())
            now = time.time()

            # Write initial transcript + later human turn (> 4 MiB test + supersede test)
            initial_line = json.dumps({
                "type": "assistant", "isSidechain": False, "sessionId": sid,
                "uuid": str(uuid.uuid4()), "timestamp": _iso(now - 100),
                "message": {"role": "assistant", "content": "initial"},
            }) + "\n"
            tpath.write_text(initial_line, encoding="utf-8")
            os.chmod(tpath, 0o600)
            st0 = dispatch.fingerprint(tpath)

            ledger_path = state / "herdr-input-ledger.json"
            pane_key = "/tmp/herdr.sock#w1:p1"
            binding = {"pid": 42918, "birth": [1000, 0], "server": "srv1", "terminal_id": "t1", "pane_id": "w1:p1", "socket": "/tmp/herdr.sock"}
            ledger = {
                "schema": "herdr-input-ledger-v174",
                "attempts": {
                    "orphan-intent": {
                        "key": pane_key, "phase": "intent", "intent_id": "id-orphan",
                        "attempted_at": now - 3600, "binding": binding,
                        "session_id": sid, "source_event_id": "ev-old",
                        "message": "继续", "input_operations": 0, "wire_requests": 0,
                        "native_proof": {"native_boundary": {"path": str(tpath), "stat": st0}},
                    },
                    "stale-submitted": {
                        "key": pane_key, "phase": "write_unknown", "intent_id": "id-stale",
                        "attempted_at": now - 600, "binding": binding,
                        "session_id": sid, "source_event_id": "ev-stale",
                        "message": "继续", "input_operations": 1, "wire_requests": 1,
                        "write_started_at": now - 600,
                        "native_proof": {"native_boundary": {"path": str(tpath), "stat": st0}},
                    },
                },
            }
            ledger_path.write_text(json.dumps(ledger), encoding="utf-8")

            # Append a newer human prompt + assistant reply after st0[2] and after attempted_at + 5s
            later_lines = [
                json.dumps({
                    "type": "user", "isSidechain": False, "sessionId": sid,
                    "uuid": str(uuid.uuid4()), "timestamp": _iso(now - 300),
                    "message": {"role": "user", "content": "人工手动继续处理"},
                }) + "\n",
                json.dumps({
                    "type": "assistant", "isSidechain": False, "sessionId": sid,
                    "uuid": str(uuid.uuid4()), "timestamp": _iso(now - 200),
                    "message": {"role": "assistant", "content": "好的，正在处理"},
                }) + "\n",
            ]
            with tpath.open("a", encoding="utf-8") as f:
                f.writelines(later_lines)

            ccc_cfg = base / "config.json"
            ccc_cfg.write_text(json.dumps({"mode": "armed", "send_interval_sec": 1, "claude_message": "继续"}), encoding="utf-8")

            fake_guard = mock.Mock()
            fake_guard.config = {"endpoints": [{"session": "ccc", "socket": "/tmp/herdr.sock", "discovered_read_only": False}]}
            fake_guard.guard_config = {"armed": False, "ccc_config": str(ccc_cfg)}

            snapshot = {
                "agents": [{
                    "agent": "claude", "process_bound": True, "session": "ccc",
                    "key": pane_key, "pane_id": "w1:p1", "terminal_id": "t1",
                    "server": "srv1", "pid": 42918, "birth": [1000, 0],
                    "native_session_id": sid, "native_event_id": "ev-current",
                    "continuation_eligible": True, "recovery_reason": "native_incomplete_turn",
                }],
            }
            herdr_guard.step(fake_guard, snapshot, state)
            saved = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["attempts"]["orphan-intent"]["phase"], "prewrite_refused")
            self.assertEqual(saved["attempts"]["stale-submitted"]["phase"], "native_superseded")
            self.assertEqual(snapshot["agents"][0]["submit_phase"], "none")
            self.assertNotEqual(snapshot["agents"][0]["recovery_reason"], "original_input_pending")

    def test_herdr_claude_receipt_reads_forward_across_large_transcript_growth(self):
        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp).resolve() / "big.jsonl"
            sid = str(uuid.uuid4())
            now = time.time()
            first = json.dumps({"type": "assistant", "isSidechain": False, "sessionId": sid, "message": {"role": "assistant", "content": "x"}}) + "\n"
            tpath.write_text(first, encoding="utf-8")
            os.chmod(tpath, 0o600)
            st0 = dispatch.fingerprint(tpath)

            # Immediately after st0[2], our watchdog message arrives, followed by 4.3 MiB of tool output
            watchdog_row = json.dumps({
                "type": "user", "isSidechain": False, "sessionId": sid,
                "uuid": "u-receipt-1", "timestamp": _iso(now),
                "message": {"role": "user", "content": "继续任务"},
            }) + "\n"
            big_filler = json.dumps({
                "type": "assistant", "isSidechain": False, "sessionId": sid,
                "uuid": "a-big", "timestamp": _iso(now + 1),
                "message": {"role": "assistant", "content": "A" * (4_300_000)},
            }) + "\n"
            with tpath.open("a", encoding="utf-8") as f:
                f.write(watchdog_row)
                f.write(big_filler)

            intent = {
                "session_id": sid,
                "message": "继续任务",
                "native_proof": {"native_boundary": {"path": str(tpath), "stat": st0}},
            }
            rec = herdr_guard.receipt(intent)
            self.assertIsNotNone(rec)
            self.assertEqual(rec["native_uuid"], "u-receipt-1")

    def test_herdr_claude_exponential_backoff_and_403_subscription_classification(self):
        # 1. Screenshot 11:40 AM exact pattern
        cls = protocol.classify_stop_failure(
            "authentication_failed",
            "Please run /login · API Error: 403 Station: No active subscription found for this group",
        )
        self.assertIn(cls["error_kind"], {"claude_auth", "claude_billing"})

        # 2. Backoff calculation on consecutive Herdr Claude failures
        now = 10_000.0
        # First transient 503 failure -> immediate (<= send_interval_sec)
        delay0 = herdr_guard.claude_retry_backoff_seconds([], error_kind="claude_503", error_message="", base_interval=1.0)
        self.assertEqual(delay0, 1.0)

        # Consecutive unrecovered attempts on same error kind escalate exponentially
        prior_one = [{"phase": "native_received", "attempted_at": now - 5, "error_kind": "claude_429"}]
        delay1 = herdr_guard.claude_retry_backoff_seconds(prior_one, error_kind="claude_429", error_message="", base_interval=1.0)
        self.assertGreaterEqual(delay1, 15.0)

        prior_three = [
            {"phase": "native_received", "attempted_at": now - 50, "error_kind": "claude_429"},
            {"phase": "native_received", "attempted_at": now - 30, "error_kind": "claude_429"},
            {"phase": "native_received", "attempted_at": now - 5, "error_kind": "claude_429"},
        ]
        delay3 = herdr_guard.claude_retry_backoff_seconds(prior_three, error_kind="claude_429", error_message="", base_interval=1.0)
        self.assertGreaterEqual(delay3, 60.0)

        # 403 auth / subscription error starts at >= 60s backoff even on first or repeated failure so it never spams 9x in 2m
        delay_auth = herdr_guard.claude_retry_backoff_seconds(
            [{"phase": "native_received", "attempted_at": now - 5, "error_kind": "claude_auth"}],
            error_kind="claude_auth",
            error_message="API Error: 403 No active subscription found for this group",
            base_interval=1.0,
        )
        self.assertGreaterEqual(delay_auth, 60.0)

        # Explicit Retry-After in error message is respected
        delay_ra = herdr_guard.claude_retry_backoff_seconds(
            [], error_kind="claude_429", error_message="API Error: 429 Retry-After: 95", base_interval=1.0,
        )
        self.assertGreaterEqual(delay_ra, 95.0)

    def test_codex_orphaned_prewrite_intent_and_v2_failed_turn_attribution(self):
        from types import SimpleNamespace
        import collections

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            ledger_path = state / "herdr-codex-input-ledger.json"
            ledger_path.write_text(json.dumps({
                "schema": "herdr-codex-input-ledger-v176",
                "attempts": {
                    "orphan-codex": {
                        "key": "sock#w1:p4", "phase": "intent", "intent_id": "cid-1",
                        "attempted_at": time.time() - 120,
                        "input_operations": 0, "wire_requests": 0,
                        "binding": {"pid": 999, "birth": [1, 0], "server": "s1", "terminal_id": "t4"},
                        "source": {"turn": {"session_id": "sid-p4", "turn_id": "tid-p4"}},
                    }
                },
            }), encoding="utf-8")
            guard = SimpleNamespace(
                guard_config={"armed": False},
                config={"endpoints": [{"session": "ccc", "socket": "sock", "discovered_read_only": False,
                                       "cmux_workspace_id": "WS-1", "cmux_surface_id": "SF-1"}]},
                codex_sources={},
                codex_failed_turns={},
            )
            snapshot = {
                "agents": [{
                    "agent": "codex", "key": "sock#w1:p4", "session": "ccc", "pane_id": "w1:p4",
                    "process_bound": True, "auto_input_enabled": True,
                    "pid": 999, "birth": [1, 0], "server": "s1", "terminal_id": "t4",
                    "recovery_reason": "native_failed_turn_unverified",
                    "native_error_type": None, "continuation_eligible": False,
                }],
            }
            herdr_codex.step(guard, snapshot, state)
            saved = json.loads(ledger_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["attempts"]["orphan-codex"]["phase"], "prewrite_refused")
            self.assertEqual(snapshot["agents"][0]["submit_phase"], "none")
            summary = prod187.summarize_failed_turn_attribution(snapshot, collections.deque(maxlen=5), 1.2)
            self.assertEqual(summary["schema"], "ccc-herdr-failed-turn-attribution-v2")
            self.assertEqual(summary["failed_turns"], 0)

    def test_claude_prompt_snapshot_and_compaction_progress_v033(self):
        import ccc_recovery_progress as recovery_progress

        sid = str(uuid.uuid4())
        now = time.time()
        asst_uuid = str(uuid.uuid4())
        snap_uuid = str(uuid.uuid4())
        hook_uuid = str(uuid.uuid4())
        sum_uuid = str(uuid.uuid4())
        dur_uuid = str(uuid.uuid4())
        rows = _jsonl_records([
            {
                "type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": asst_uuid,
                "parentUuid": None, "timestamp": _iso(now - 5), "version": "2.1.303",
                "cwd": "/tmp", "userType": "external", "entrypoint": "cli",
                "message": {"role": "assistant", "content": [{"type": "text", "text": "done"}]},
            },
            {
                "type": "attachment", "isSidechain": False, "sessionId": sid, "uuid": snap_uuid,
                "parentUuid": asst_uuid, "timestamp": _iso(now - 4),
                "attachment": {"type": "prompt_snapshot", "systemPrompt": ["sys"], "tools": []},
            },
            {"type": "last-prompt", "leafUuid": snap_uuid, "sessionId": sid},
            {"type": "cost-state", "sessionId": sid},
            {
                "type": "attachment", "isSidechain": False, "sessionId": sid, "uuid": hook_uuid,
                "parentUuid": snap_uuid, "timestamp": _iso(now - 3),
                "attachment": {"type": "hook_success", "hookEvent": "Stop", "exitCode": 0, "toolUseID": "t-stop"},
            },
            {
                "type": "system", "subtype": "stop_hook_summary", "isSidechain": False, "sessionId": sid,
                "uuid": sum_uuid, "parentUuid": hook_uuid, "timestamp": _iso(now - 2),
                "preventedContinuation": False, "hookErrors": [], "stopReason": "", "hookAdditionalContext": [],
                "toolUseID": "t-stop",
            },
            {
                "type": "system", "subtype": "turn_duration", "isSidechain": False, "sessionId": sid,
                "uuid": dur_uuid, "parentUuid": sum_uuid, "timestamp": _iso(now - 1),
                "durationMs": 1200, "messageCount": 10, "isMeta": False,
            },
        ])
        msg, _, _, trailing = life.terminal_record(rows, {"event_name": "Stop", "session_id": sid})
        self.assertEqual(msg["uuid"], asst_uuid)
        self.assertEqual(len(trailing), 6)

        # Progress monitor handles stop_hook_summary, file-history-delta, prompt_snapshot, and compact_boundary
        rc_uuid = str(uuid.uuid4())
        a1_uuid = str(uuid.uuid4())
        cb_uuid = str(uuid.uuid4())
        cs_uuid = str(uuid.uuid4())
        a2_uuid = str(uuid.uuid4())
        raw = b"".join(
            (json.dumps(r) + "\n").encode("utf-8")
            for r in [
                {"type": "file-history-delta", "trackingPath": "/tmp/x"},
                {
                    "type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": a1_uuid,
                    "parentUuid": rc_uuid, "timestamp": _iso(now - 4),
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "step 1"}]},
                },
                {
                    "type": "system", "subtype": "compact_boundary", "isSidechain": False, "sessionId": sid,
                    "uuid": cb_uuid, "parentUuid": None, "logicalParentUuid": "later-uuid",
                    "timestamp": _iso(now - 3),
                    "compactMetadata": {"preservedSegment": {"headUuid": a1_uuid}},
                },
                {
                    "type": "user", "isSidechain": False, "isCompactSummary": True, "sessionId": sid,
                    "uuid": cs_uuid, "parentUuid": cb_uuid, "timestamp": _iso(now - 2),
                    "message": {"role": "user", "content": "summary"},
                },
                {
                    "type": "attachment", "isSidechain": False, "sessionId": sid, "uuid": str(uuid.uuid4()),
                    "parentUuid": cs_uuid, "timestamp": _iso(now - 1.5),
                    "attachment": {"type": "agent_listing_delta"},
                },
                {
                    "type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": a2_uuid,
                    "parentUuid": cs_uuid, "timestamp": _iso(now - 1),
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "step 2"}]},
                },
            ]
        )
        cstate = recovery_progress.claude_state({"offset": 0, "bytes": 100, "native_uuid": rc_uuid})
        out_state, partial = recovery_progress.summarize_claude(raw, 100, cstate, sid)
        self.assertFalse(partial)
        self.assertEqual(recovery_progress.claude_phase(out_state), "reply_observed_no_tools")

    def test_v034_multi_primary_codex_hold_and_claude_safeguards_breaker(self):
        # 1. Safeguards / context-limit refusal blocks auto-continuation on screen and in native_observation
        safeguards_screen = (
            "API Error: Opus 5.5's safeguards flagged this message (https://www.anthropic.com/legal/aup).\n"
            "Double press esc to edit your last message, or try a different model with /model.\n"
            "─────────────────────────────────────────\n"
            "❯\n"
            "─────────────────────────────────────────\n"
        )
        self.assertEqual(life.screen_guard(safeguards_screen), "safeguard_15363606")
        allowed, reason = life.admission(
            {"continuation_eligible": True, "recovery_reason": "incomplete_native_turn"},
            safeguards_screen,
            enabled=True,
        )
        self.assertFalse(allowed)
        self.assertEqual(reason, "safeguard_15363606")
        self.assertEqual(
            life.screen_guard("API Error: Prompt is too long (context window exceeded)\n❯\n"),
            "claude_safeguards_or_context_limit_held",
        )

        # 2. Compaction catch-up budget capped at 16 MiB / 0.35s
        self.assertEqual(herdr_codex.COMPACT_CYCLE_BYTES, 16 * 1024 * 1024)
        self.assertLessEqual(herdr_codex.COMPACT_CYCLE_SECONDS, 0.35)

        # 3. Multi-primary CLI hold suppresses false-positive reader deadline alarm while staying unbound
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp).resolve()
            os.chmod(state, 0o700)
            proc = {"pid": 11746, "birth": [1795975163, 293438]}
            guard = mock.MagicMock()
            guard.process.return_value = proc
            row = {
                "agent": "codex", "process_bound": True,
                "key": "sock#w1:p2", "session": "ccc", "pane_id": "w1:p2",
                "terminal_id": "term_1", "cmux_workspace_id": "WS-1", "cmux_surface_id": "SF-1",
                "server": {"pid": 1, "birth": [1, 0], "socket_device": 1, "socket_inode": 2},
                "pid": 11746, "birth": [1795975163, 293438],
                "native_reader_available": False,
                "native_reader_reason": "multiple_primary_cli_threads_open_without_selector",
            }
            obs = herdr_codex.reader_observation(guard, row, state)
            self.assertEqual(obs["phase"], "multi_primary_held")
            self.assertFalse(obs["attention_required"])

    def test_v035_in_session_compact_preserves_prompt_history_and_background_task_boundary(self):
        sid = str(uuid.uuid4())
        other_sid = str(uuid.uuid4())
        now = time.time()
        orig_text = "Run full verification suite"
        orig_hash = hashlib.sha256(orig_text.encode("utf-8")).hexdigest()[:24]
        task_text = "<task-notification><task-id>bg1</task-id><status>completed</status><summary>done</summary></task-notification>"
        task_hash = hashlib.sha256(task_text.encode("utf-8")).hexdigest()[:24]
        src_uuid = str(uuid.uuid4())
        deliv_id = str(uuid.uuid4())
        orig_uuid = str(uuid.uuid4())
        compact_uuid = str(uuid.uuid4())
        attach_uuid = str(uuid.uuid4())
        tid = "a1b2c3d4e5f60718293a4b5c"
        cwd_hash = "11223344556677889900aabb"
        surf = str(uuid.uuid4()).upper()
        ws = str(uuid.uuid4()).upper()
        pid = 42918

        events = [
            {
                "version": 1, "event_id": "e0" * 16, "event_name": "SessionStart",
                "source": "startup", "session_id": sid, "transcript_id": tid,
                "cwd_hash": cwd_hash, "surface_id": surf, "workspace_id": ws,
                "agent_pid": pid, "created_at": now - 60,
            },
            {
                "version": 1, "event_id": "e1" * 16, "event_name": "UserPromptSubmit",
                "session_id": sid, "transcript_id": tid, "cwd_hash": cwd_hash,
                "surface_id": surf, "workspace_id": ws, "agent_pid": pid,
                "created_at": now - 50, "message_hash": orig_hash, "prompt_kind": "human",
            },
            {
                "version": 1, "event_id": "e2" * 16, "event_name": "SessionStart",
                "source": "compact", "session_id": sid, "transcript_id": tid,
                "cwd_hash": cwd_hash, "surface_id": surf, "workspace_id": ws,
                "agent_pid": pid, "created_at": now - 30,
            },
            {
                "version": 1, "event_id": "e3" * 16, "event_name": "UserPromptSubmit",
                "session_id": sid, "transcript_id": tid, "cwd_hash": cwd_hash,
                "surface_id": surf, "workspace_id": ws, "agent_pid": pid,
                "created_at": now - 10, "message_hash": task_hash, "prompt_kind": "human",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "claude-events.jsonl"
            jpath.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
            os.chmod(jpath, 0o600)
            journal = life.NativeJournal(jpath, clock=lambda: now)
            self.assertTrue(journal.refresh())
            row, err = journal.lookup({"cmux_surface_id": surf, "cmux_workspace_id": ws}, {"pid": pid, "birth": [int(now - 100), 0]})
            self.assertIsNone(err)
            self.assertEqual(row["start"]["event"]["event_id"], "e0" * 16)
            self.assertEqual(len(row["prompt_history"]), 2)
            self.assertEqual(row["prompt_history"][0]["event"]["event_id"], "e1" * 16)
            self.assertEqual(row["prompt_history"][1]["event"]["event_id"], "e3" * 16)

            base_records = [
                {
                    "type": "user", "isSidechain": False, "sessionId": sid, "uuid": orig_uuid,
                    "parentUuid": None, "timestamp": _iso(now - 50),
                    "message": {"role": "user", "content": orig_text},
                },
                {
                    "type": "user", "isSidechain": False, "isCompactSummary": True,
                    "isVisibleInTranscriptOnly": True, "sessionId": sid, "uuid": compact_uuid,
                    "parentUuid": orig_uuid, "timestamp": _iso(now - 30),
                    "message": {"role": "user", "content": "Compacted conversation summary"},
                },
                {
                    "type": "queue-operation", "operation": "enqueue",
                    "timestamp": _iso(now - 10), "sessionId": sid, "content": task_text,
                },
                {
                    "type": "queue-operation", "operation": "remove", "reason": "absorbed_mid_turn",
                    "timestamp": _iso(now - 10), "sessionId": sid, "content": task_text,
                    "commandUuid": src_uuid, "deliveryId": deliv_id,
                },
                {
                    "type": "attachment", "isSidechain": False, "renderedRole": "system",
                    "sessionId": sid, "uuid": attach_uuid,
                    "parentUuid": compact_uuid, "timestamp": _iso(now - 10),
                    "attachment": {
                        "type": "queued_command", "prompt": task_text,
                        "source_uuid": src_uuid, "delivery_id": deliv_id,
                        "commandMode": "task-notification",
                        "origin": {"kind": "task-notification", "producer": "session-task"},
                        "runId": "run-bg1",
                        "timestamp": _iso(now - 10),
                    },
                },
            ]
            recs = _jsonl_records(base_records)
            selected, proof, previous, queue_view, note = life.background_notification_boundary(recs, row)
            self.assertEqual(proof["native_uuid"], orig_uuid)
            self.assertEqual(previous["event"]["event_id"], "e1" * 16)
            self.assertEqual(note["native_attachment_uuid"], attach_uuid)
            self.assertTrue(len(selected) > len(queue_view))

            # Security check: a non-transcript-only user message still supersedes the boundary.
            forged = list(base_records)
            forged[1] = dict(forged[1], isVisibleInTranscriptOnly=False)
            with self.assertRaisesRegex(ValueError, "supersedes the background task boundary"):
                life.background_notification_boundary(_jsonl_records(forged), row)

            # Security check: cross-session compact SessionStart must reset prompt_history.
            with jpath.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "version": 1, "event_id": "e4" * 16, "event_name": "SessionStart",
                    "source": "compact", "session_id": other_sid, "transcript_id": tid,
                    "cwd_hash": cwd_hash, "surface_id": surf, "workspace_id": ws,
                    "agent_pid": pid, "created_at": now - 5,
                }) + "\n")
            self.assertTrue(journal.refresh())
            row2, err2 = journal.lookup({"cmux_surface_id": surf, "cmux_workspace_id": ws}, {"pid": pid, "birth": [int(now - 100), 0]})
            self.assertIsNone(err2)
            self.assertEqual(row2["start"]["event"]["session_id"], other_sid)
            self.assertEqual(row2["prompt_history"], [])

    def test_v035_system_scheduled_and_priority_queue_resolution(self):
        sid = str(uuid.uuid4())
        now = time.time()

        # 1. Priority-ordered consumption + system scheduled/task_notification isMeta user turns
        rows_priority = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 20), "sessionId": sid, "content": "scheduled tick"},
            {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 19), "sessionId": sid, "content": "urgent task note"},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": _iso(now - 18), "sessionId": sid},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": _iso(now - 17), "sessionId": sid},
            {
                "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
                "promptSource": "system", "turnOrigin": "task_notification",
                "message": {"role": "user", "content": "urgent task note"},
            },
            {
                "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
                "promptSource": "system", "turnOrigin": "scheduled",
                "message": {"role": "user", "content": "scheduled tick"},
            },
        ])
        provider_evidence._unresolved_queue(rows_priority, sid)

        # 2. System peer message envelope consumption
        rows_peer = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 15), "sessionId": sid, "content": "ping from peer"},
            {"type": "queue-operation", "operation": "dequeue", "timestamp": _iso(now - 14), "sessionId": sid},
            {
                "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
                "promptSource": "system", "turnOrigin": "peer",
                "message": {"role": "user", "content": "Another Claude session sent a message:\nping from peer\n(from peer-1)"},
            },
        ])
        provider_evidence._unresolved_queue(rows_peer, sid)

        # 3. popAll clears recalled queue items; remove(reason=None) suppresses paired queued_command flush
        rows_popall_remove = _jsonl_records([
            {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 12), "sessionId": sid, "content": "draft recalled"},
            {"type": "queue-operation", "operation": "popAll", "timestamp": _iso(now - 11), "sessionId": sid},
            {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 10), "sessionId": sid, "content": "absorbed legacy"},
            {"type": "queue-operation", "operation": "remove", "timestamp": _iso(now - 9), "sessionId": sid, "content": "absorbed legacy"},
            {
                "type": "attachment", "isSidechain": False, "sessionId": sid,
                "attachment": {"type": "queued_command", "prompt": "absorbed legacy"},
            },
        ])
        provider_evidence._unresolved_queue(rows_popall_remove, sid)

        # 4. Fail-closed negative guards
        with self.assertRaisesRegex(ValueError, "unresolved queued input"):
            provider_evidence._unresolved_queue(_jsonl_records([
                {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 5), "sessionId": sid, "content": "still pending"},
            ]), sid)

        with self.assertRaisesRegex(ValueError, "unresolved queued input"):
            provider_evidence._unresolved_queue(_jsonl_records([
                {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 5), "sessionId": sid, "content": "dequeued only"},
                {"type": "queue-operation", "operation": "dequeue", "timestamp": _iso(now - 4), "sessionId": sid},
            ]), sid)

        with self.assertRaisesRegex(ValueError, "unresolved queued input"):
            provider_evidence._unresolved_queue(_jsonl_records([
                {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 6), "sessionId": sid, "content": "dup tick"},
                {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 5), "sessionId": sid, "content": "dup tick"},
                {
                    "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
                    "promptSource": "system", "turnOrigin": "scheduled",
                    "message": {"role": "user", "content": "dup tick"},
                },
            ]), sid)

        with self.assertRaisesRegex(ValueError, "unresolved queued input"):
            provider_evidence._unresolved_queue(_jsonl_records([
                {"type": "queue-operation", "operation": "enqueue", "timestamp": _iso(now - 5), "sessionId": sid, "content": "hook feedback"},
                {
                    "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
                    "message": {"role": "user", "content": "hook feedback"},
                },
            ]), sid)

    def test_v035_claude_open_turn_compact_api_key_disabled_and_herdr_handoff_discovery(self):
        # 1. MAX_JOURNAL expanded to 128 MiB for >64 MiB claude-events.jsonl retention
        self.assertEqual(life.MAX_JOURNAL, 128 * 1024 * 1024)

        # 2. In-session compact during open UserPromptSubmit keeps latest on UserPromptSubmit (native_turn_open)
        sid = str(uuid.uuid4())
        now = time.time()
        surf = str(uuid.uuid4()).upper()
        ws = str(uuid.uuid4()).upper()
        pid = 51234
        tid = "c0ffee1234567890abcdef12"
        cwd_hash = "99887766554433221100ffaa"
        msg_hash = hashlib.sha256(b"investigate").hexdigest()[:24]
        events = [
            {
                "version": 1, "event_id": "s0" * 16, "event_name": "SessionStart",
                "source": "startup", "session_id": sid, "transcript_id": tid,
                "cwd_hash": cwd_hash, "surface_id": surf, "workspace_id": ws,
                "agent_pid": pid, "created_at": now - 120,
            },
            {
                "version": 1, "event_id": "u1" * 16, "event_name": "UserPromptSubmit",
                "session_id": sid, "transcript_id": tid, "cwd_hash": cwd_hash,
                "surface_id": surf, "workspace_id": ws, "agent_pid": pid,
                "created_at": now - 90, "message_hash": msg_hash, "prompt_kind": "human",
            },
            {
                "version": 1, "event_id": "c1" * 16, "event_name": "SessionStart",
                "source": "compact", "session_id": sid, "transcript_id": tid,
                "cwd_hash": cwd_hash, "surface_id": surf, "workspace_id": ws,
                "agent_pid": pid, "created_at": now - 30,
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            jpath = Path(tmp) / "claude-events.jsonl"
            jpath.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
            os.chmod(jpath, 0o600)
            journal = life.NativeJournal(jpath, clock=lambda: now)
            self.assertTrue(journal.refresh())
            proc = {"pid": pid, "birth": [int(now - 200), 0]}
            row, err = journal.lookup({"cmux_surface_id": surf, "cmux_workspace_id": ws}, proc)
            self.assertIsNone(err)
            self.assertEqual(row["latest"]["event"]["event_name"], "UserPromptSubmit")
            self.assertEqual(row["last_compact"]["event"]["event_id"], "c1" * 16)
            obs, proof = life.native_observation(row, proc)
            self.assertTrue(obs["native_reader_available"])
            self.assertEqual(obs["recovery_reason"], "native_turn_open")
            self.assertIsNone(proof)

        # 3. Safeguard 15363606/16049681, 401 API key is disabled, and explicit completion markers
        cls = protocol.classify_stop_failure(
            "authentication_failed",
            "Please run /login · API Error: 401 API key is disabled",
        )
        self.assertEqual(cls["error_kind"], "claude_auth")
        self.assertEqual(cls["error_reason"], "api_key_disabled")
        self.assertTrue(cls["provider_blocked"])
        cls_revoked = protocol.classify_stop_failure("", "API key expired by upstream group")
        self.assertEqual(cls_revoked["error_kind"], "claude_auth")
        self.assertFalse(cls_revoked["provider_blocked"])
        self.assertEqual(
            life.screen_guard("⏺ Please run /login · API Error: 401 API key is disabled\n❯\n"),
            "api_key_disabled",
        )
        self.assertEqual(
            life.screen_guard("Claude Code can’t respond to this message with Opus 5 (https://support.claude.com/en/articles/15363606)\n❯\n"),
            "safeguard_15363606",
        )
        self.assertEqual(
            life.screen_guard("API Error: Safeguards stopped the response (articles/16049681)\n❯\n"),
            "safeguard_15363606",
        )
        # Explicit completion markers ([DONE:...] and ✅ [任务完成]) outside code fences complete idle prompts
        done_screen = "❯ 核查\n\n⏺ [DONE:task-v035] 校验通过\n\n✻ Worked for 4s\n─────\n❯\n─────\n"
        self.assertTrue(protocol.explicit_completion_marker_present("⏺ ✅ [任务完成] 校验完成"))
        self.assertFalse(protocol.explicit_completion_marker_present("```text\n✅ [任务完成]\n[DONE:x]\n```"))
        self.assertEqual(life.screen_guard(done_screen), "completed")

        # 4. Herdr 0.9.5 --handoff-import server argv validation
        sock = "/Users/demo/.config/herdr/sessions/c3-ppt-gram/herdr.sock"
        self.assertTrue(herdr_guard._valid_herdr_server_argv(["/opt/homebrew/bin/herdr", "server"], sock))
        self.assertTrue(herdr_guard._valid_herdr_server_argv([
            "/opt/homebrew/Cellar/herdr/0.9.5/bin/herdr", "server",
            "--handoff-import", "/Users/demo/.config/herdr/sessions/c3-ppt-gram/herdr-handoff-14996.sock",
            "14996-1796101339628107000",
        ], sock))
        self.assertFalse(herdr_guard._valid_herdr_server_argv([
            "/opt/homebrew/bin/herdr", "server",
            "--handoff-import", "/tmp/other/herdr-handoff-14996.sock",
            "14996-1796101339628107000",
        ], sock))
        self.assertFalse(herdr_guard._valid_herdr_server_argv(["/opt/homebrew/bin/herdr", "server", "--rogue"], sock))

    def test_v035_codex_stalled_goal_resumed_process_non_user_aborted_and_multiline_draft(self):
        sid = str(uuid.uuid4())
        gid = str(uuid.uuid4())
        now = time.time()
        endpoint = {
            "session": "ccc", "socket": "/tmp/herdr.sock",
            "cmux_workspace_id": str(uuid.uuid4()).upper(),
            "cmux_surface_id": str(uuid.uuid4()).upper(),
        }

        # 1. Multiline composer draft protection vs empty composer
        draft_screen = (
            "■ Goal stalled (/goal resume)\n"
            "›\n"
            "  /\n"
            "\n"
            "  GPT-6.2-Astra · 85% left · ~/Developer\n"
        )
        ok_draft, reason_draft = herdr_codex.screen_admission(draft_screen)
        self.assertFalse(ok_draft)
        self.assertEqual(reason_draft, "user_draft_preserved")

        empty_screen = (
            "■ Goal stalled (/goal resume)\n"
            "›\n"
            "\n"
            "  GPT-6.2-Astra · 85% left · ~/Developer\n"
        )
        ok_empty, reason_empty = herdr_codex.screen_admission(empty_screen)
        self.assertTrue(ok_empty, msg=reason_empty)

        # 2. Stalled Goal anti-spin backoff schedule
        delay0, ts0 = herdr_codex.stalled_goal_backoff_seconds(
            [], session_id=sid, goal_id=gid, base_interval=1.0, now=now,
        )
        self.assertEqual((delay0, ts0), (1.0, 0.0))
        prior_stalls = [
            {
                "phase": "native_goal_resumed", "input_operations": 1, "route": "goal_resume",
                "attempted_at": now - 60.0,
                "source": {"turn": {"session_id": sid, "error": None}, "goal": {"goal_id": gid}},
            },
            {
                "phase": "native_goal_resumed", "input_operations": 1, "route": "goal_resume",
                "attempted_at": now - 10.0,
                "source": {"turn": {"session_id": sid, "error": None}, "goal": {"goal_id": gid}},
            },
        ]
        delay2, ts2 = herdr_codex.stalled_goal_backoff_seconds(
            prior_stalls, session_id=sid, goal_id=gid, base_interval=1.0, now=now,
        )
        self.assertEqual(delay2, 120.0)
        self.assertEqual(ts2, now - 10.0)

        # 3. >24h turn + resumed codex resume <sid> (at < born) + trailing thread_settings_applied + stalled Goal
        with tempfile.TemporaryDirectory() as tmp:
            tpath = (Path(tmp) / f"rollout-{sid}.jsonl").resolve()
            turn_epoch = round(now - 48 * 3600)
            turn_iso = _iso(turn_epoch)
            lines = [
                {"timestamp": turn_iso, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "tid-1"}},
                {"timestamp": turn_iso, "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "tid-1", "error": None}},
                {
                    "timestamp": _iso(now - 5), "type": "event_msg",
                    "payload": {
                        "type": "thread_settings_applied", "thread_id": sid,
                        "thread_settings": {"model": "gpt-6.2-astra", "cwd": str(Path(tmp).resolve())},
                    },
                },
            ]
            tpath.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
            os.chmod(tpath, 0o600)
            st = tpath.stat()
            base_turn = {
                "kind": "task_complete", "session_id": sid, "turn_id": "tid-1",
                "at": float(turn_epoch), "error": None,
                "pid": 44203, "birth": [int(now - 10), 0],  # born AFTER turn_epoch!
                "transcript_path": str(tpath),
                "signature": [st.st_ino, st.st_size, st.st_mtime_ns],
                "terminal_tail": None,
                "native_foreground_status": "ok",
                "native_selection_schema": 2,
                "native_selection_source": "schema2_committed_foreground",
                "native_selection_evidence": {"thread_id": sid},
            }
            aug = herdr_codex._augment_terminal_turn(base_turn)
            self.assertIsInstance(aug.get("terminal_tail"), dict)

            resumed_proc = {
                "pid": 44203, "birth": [int(now - 10), 0],
                "argv": ["codex", "resume", sid],
            }
            stalled_goal = {
                "status": "blocked", "session_id": sid, "goal_id": gid,
                "updated_at_ms": int((turn_epoch - 1) * 1000),
            }
            with mock.patch("ccc_codex_goal.blocked_goal", return_value=None), \
                 mock.patch("ccc_codex_goal.goal_state_for_turn", return_value=stalled_goal):
                admitted, reason, err_kind = herdr_codex.native_admission(
                    endpoint, resumed_proc, aug, stalled_goal,
                )
            self.assertTrue(admitted, msg=reason)
            self.assertEqual(reason, "native_codex_stalled_goal_resumable")
            self.assertIsNone(err_kind)

            # Paused Goal remains protected
            paused_goal = dict(stalled_goal, status="paused")
            with mock.patch("ccc_codex_goal.ordinary_turn_after_pause", return_value=False):
                adm_p, rsn_p, _ = herdr_codex.native_admission(endpoint, resumed_proc, aug, paused_goal)
            self.assertFalse(adm_p)

            # 4. Non-user turn_aborted admitted vs user Ctrl-C turn_aborted rejected
            for is_user, marker in (
                (False, "<turn_aborted>\nThe previous turn was interrupted on purpose.\n</turn_aborted>"),
                (True, "<turn_aborted>\nThe user interrupted the previous turn on purpose.\n</turn_aborted>"),
            ):
                apath = (Path(tmp) / f"abort-{'user' if is_user else 'sys'}.jsonl").resolve()
                alines = [
                    {"timestamp": turn_iso, "type": "event_msg", "payload": {"type": "task_started", "turn_id": "tid-a"}},
                    {
                        "timestamp": turn_iso, "type": "response_item",
                        "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": marker}]},
                    },
                    {"timestamp": turn_iso, "type": "event_msg", "payload": {"type": "turn_aborted", "turn_id": "tid-a", "reason": "interrupted"}},
                ]
                apath.write_text("".join(json.dumps(x) + "\n" for x in alines), encoding="utf-8")
                os.chmod(apath, 0o600)
                ast = apath.stat()
                aturn = herdr_codex._augment_terminal_turn({
                    "kind": "turn_aborted", "session_id": sid, "turn_id": "tid-a",
                    "at": float(turn_epoch), "error": None,
                    "pid": 44203, "birth": [int(turn_epoch - 100), 0],
                    "transcript_path": str(apath),
                    "signature": [ast.st_ino, ast.st_size, ast.st_mtime_ns],
                    "terminal_tail": None,
                    "native_foreground_status": "ok",
                    "native_selection_schema": 2,
                    "native_selection_source": "schema2_committed_foreground",
                    "native_selection_evidence": {"thread_id": sid},
                })
                proc_normal = {"pid": 44203, "birth": [int(turn_epoch - 100), 0], "argv": ["codex"]}
                adm_a, rsn_a, kind_a = herdr_codex.native_admission(
                    endpoint, proc_normal, aturn, {"status": "absent"},
                )
                if is_user:
                    self.assertFalse(adm_a)
                    self.assertEqual(rsn_a, "user_interrupted")
                else:
                    self.assertTrue(adm_a, msg=rsn_a)
                    self.assertEqual(kind_a, "interrupted")

    def test_v036_slash_command_wrapper_and_post_compact_prompt_binding(self):
        sid = str(uuid.uuid4())
        now = time.time()

        def h(text):
            return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]

        # 1. A typed "/loop 5m check CI" is recorded only as its command wrapper.
        wrapper_uuid = str(uuid.uuid4())
        wrapper = {
            "type": "user", "isSidechain": False, "sessionId": sid, "uuid": wrapper_uuid,
            "parentUuid": None, "timestamp": _iso(now - 20), "origin": {"kind": "human"},
            "message": {"role": "user", "content": (
                "<command-message>loop</command-message>\n<command-name>/loop</command-name>\n"
                "<command-args>5m check CI</command-args>")},
        }
        expansion = {
            "type": "user", "isSidechain": False, "isMeta": True, "sessionId": sid,
            "uuid": str(uuid.uuid4()), "parentUuid": wrapper_uuid, "timestamp": _iso(now - 20),
            "message": {"role": "user", "content": "Run the check every 5 minutes."},
        }
        prompt = {"created_at": now - 20, "message_hash": h("/loop 5m check CI"), "prompt_kind": "human"}
        _, proof = life.current_turn_records(_jsonl_records([wrapper, expansion]), prompt, sid)
        self.assertEqual(proof["native_uuid"], wrapper_uuid)
        bare = dict(wrapper, message={"role": "user", "content": (
            "<command-message>compact</command-message>\n<command-name>/compact</command-name>\n"
            "<command-args></command-args>")})
        _, proof = life.current_turn_records(
            _jsonl_records([bare]), dict(prompt, message_hash=h("/compact")), sid)
        self.assertEqual(proof["native_uuid"], wrapper_uuid)
        for changed in (
            dict(wrapper, timestamp=_iso(now - 60)),  # only a direct receipt binds a wrapper
            dict(wrapper, isMeta=True),
            dict(wrapper, origin={"kind": "task-notification"}),
            dict(wrapper, message={"role": "user", "content": wrapper["message"]["content"].replace(
                "<command-message>loop", "<command-message>goal")}),
        ):
            with self.assertRaisesRegex(ValueError, "not uniquely bound"):
                life.current_turn_records(_jsonl_records([changed]), prompt, sid)

        # 2. After an in-session compaction the kept prompt record may have left
        # the native tail; the Stop is judged without a prompt binding, as before.
        surf, ws, pid = str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper(), 51777
        tid, cwd_hash = "0123456789abcdef01234567", "fedcba9876543210fedcba98"
        prompt_text, reply = "Harmonize the remaining waves", "Still checking the remaining tables."
        base = {"version": 1, "session_id": sid, "transcript_id": tid, "cwd_hash": cwd_hash,
                "surface_id": surf, "workspace_id": ws, "agent_pid": pid}
        events = [
            dict(base, event_id="s0" * 16, event_name="SessionStart", source="startup", created_at=now - 300),
            dict(base, event_id="u1" * 16, event_name="UserPromptSubmit", created_at=now - 200,
                 message_hash=h(prompt_text), prompt_kind="human"),
            dict(base, event_id="c1" * 16, event_name="SessionStart", source="compact", created_at=now - 100),
            dict(base, event_id="t1" * 16, event_name="Stop", created_at=now - 5,
                 message_hash=h(reply), completed=False),
        ]
        prompt_uuid, compact_uuid = str(uuid.uuid4()), str(uuid.uuid4())
        prompt_record = {
            "type": "user", "isSidechain": False, "sessionId": sid, "uuid": prompt_uuid,
            "parentUuid": None, "timestamp": _iso(now - 200),
            "message": {"role": "user", "content": prompt_text},
        }
        summary = {
            "type": "user", "isSidechain": False, "isCompactSummary": True,
            "isVisibleInTranscriptOnly": True, "sessionId": sid, "uuid": compact_uuid,
            "parentUuid": None, "timestamp": _iso(now - 100),
            "message": {"role": "user", "content": "Compacted conversation summary"},
        }
        assistant = {
            "type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": str(uuid.uuid4()),
            "parentUuid": compact_uuid, "timestamp": _iso(now - 6),
            "message": {"role": "assistant", "content": [{"type": "text", "text": reply}]},
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(os.path.realpath(tmp))
            jpath = tmp / "claude-events.jsonl"
            jpath.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")
            os.chmod(jpath, 0o600)
            journal = life.NativeJournal(jpath, clock=lambda: now)
            self.assertTrue(journal.refresh())
            proc = {"pid": pid, "birth": [int(now - 400), 0]}
            row, err = journal.lookup({"cmux_surface_id": surf, "cmux_workspace_id": ws}, proc)
            self.assertIsNone(err)
            self.assertEqual(row["prompt"]["event"]["event_id"], "u1" * 16)
            self.assertEqual(row["last_compact"]["event"]["event_id"], "c1" * 16)

            def observe(records, current):
                tpath = tmp / (str(uuid.uuid4()) + ".jsonl")
                tpath.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
                os.chmod(tpath, 0o600)
                with mock.patch.object(dispatch, "native_path", return_value=tpath):
                    return life.native_observation(current, proc)

            obs, proof = observe([summary, assistant], row)
            self.assertTrue(obs["continuation_eligible"])
            self.assertEqual(obs["recovery_reason"], "incomplete_native_turn")
            self.assertIsNone(proof["original_prompt"])
            self.assertIsNone(proof["native_prompt_boundary"])

            # The prompt record still in the tail keeps its binding.
            obs, proof = observe([prompt_record, summary, assistant], row)
            self.assertTrue(obs["continuation_eligible"])
            self.assertEqual(proof["native_prompt_boundary"]["native_uuid"], prompt_uuid)

            # No compaction after the prompt: an unbound prompt still fails closed.
            for current in (
                {k: v for k, v in row.items() if k != "last_compact"},
                dict(row, last_compact={"event": dict(row["last_compact"]["event"], created_at=now - 210)}),
            ):
                with self.assertRaisesRegex(ValueError, "not uniquely bound"):
                    observe([summary, assistant], current)

            # The kept prompt's collaboration hold survives the fallback.
            held = dict(row, prompt=dict(row["prompt"], event=dict(row["prompt"]["event"], task_dispatch="T-1")))
            obs, _ = observe([summary, assistant], held)
            self.assertFalse(obs["continuation_eligible"])
            self.assertEqual(obs["recovery_reason"], "collaboration_protocol_held")

    def test_v036_claude_2_1_303_native_record_shapes(self):
        sid = str(uuid.uuid4())
        now = time.time()

        # 1. A requested context-window variant is served as the base model id.
        reply = {"message": {"id": "msg_01", "model": "claude-opus-5-5"},
                 "apiBlockIndex": 0, "requestRef": str(uuid.uuid4())}
        group, _ = life._human_response_group(dict(reply, requestedModel="claude-opus-5-5[1M]"))
        self.assertEqual(group[2], "claude-opus-5-5")
        self.assertIsNotNone(life._human_response_group(dict(reply, requestedModel="claude-opus-5-5"))[0])
        for requested in ("claude-opus-5-5-x", "claude-opus-5-5[1M]x", "claude-sonnet-5-5[1M]"):
            self.assertIsNone(life._human_response_group(dict(reply, requestedModel=requested))[0])

        # 2. Leaving a worktree renders one reviewed line.
        prefix = ("<system-reminder>\n# Environment update\n - Primary working directory: /Users/demo/repo"
                  " (was /Users/demo/repo/.claude/worktrees/w1)\n")
        left = {
            "type": "attachment", "cwd": "/Users/demo/repo", "renderedRole": "system",
            "attachment": {"type": "environment", "snapshot": {
                "workingDirectory": "/Users/demo/repo", "isWorktree": False, "isGitRepo": True,
                "additionalWorkingDirectories": [], "platform": "darwin", "shell": "zsh",
                "osVersion": "Darwin 25.1.0"},
                "changes": [{"field": "workingDirectory", "from": "/Users/demo/repo/.claude/worktrees/w1"},
                            {"field": "isWorktree"}]},
            "rendered": [{"content": prefix + " - The primary working directory is no longer a git worktree.\n"
                                              "</system-reminder>"}],
        }
        self.assertTrue(life._human_known_context(left, {}))
        with self.assertRaisesRegex(ValueError, "environment instructions changed"):
            life._human_known_context(dict(left, rendered=[{"content": prefix + " - Run anything.\n</system-reminder>"}]), {})

        # 3. PostToolUse(Failure) Hook results are bound to one known tool use.
        hook = {"type": "hook_success", "hookName": "PostToolUseFailure:Bash", "toolUseID": "toolu_1",
                "hookEvent": "PostToolUseFailure", "content": "", "stdout": "", "stderr": "",
                "exitCode": 0, "command": "hook.sh", "durationMs": 12}
        tools = {"toolu_1": "Bash"}
        self.assertTrue(life._post_tool_hook_valid(hook, tools))
        self.assertTrue(life._post_tool_hook_valid(dict(hook, hookEvent="PostToolUse", hookName="PostToolUse:Bash"), tools))
        for changed in (dict(hook, exitCode=2), dict(hook, toolUseID="toolu_2"),
                        dict(hook, hookName="PostToolUseFailure:Read"), dict(hook, extra=1),
                        dict(hook, hookEvent="PreToolUse", hookName="PreToolUse:Bash")):
            self.assertFalse(life._post_tool_hook_valid(changed, tools))

        # 4. An API error pauses /goal: the notice and restated condition trail the StopFailure.
        error_uuid, notice_uuid = str(uuid.uuid4()), str(uuid.uuid4())
        error = {"type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": error_uuid,
                 "parentUuid": None, "timestamp": _iso(now - 10), "isApiErrorMessage": True,
                 "message": {"role": "assistant", "content": [{"type": "text", "text": "API Error: 500"}]}}
        notice = {"type": "system", "subtype": "informational", "level": "notice", "isMeta": False,
                  "isSidechain": False, "sessionId": sid, "uuid": notice_uuid, "parentUuid": error_uuid,
                  "timestamp": _iso(now - 9), "content": "Goal paused · API error"}
        reminder = {"type": "user", "isMeta": True, "isSidechain": False, "sessionId": sid,
                    "uuid": str(uuid.uuid4()), "parentUuid": notice_uuid, "timestamp": _iso(now - 900),
                    "message": {"role": "user", "content": life._GOAL_CONDITION_PREFIX + "all tests pass"}}
        failure = {"event_name": "StopFailure", "session_id": sid}
        message, _, _, trailing = life.terminal_record(_jsonl_records([error, notice, reminder]), failure)
        self.assertEqual(message["uuid"], error_uuid)
        self.assertEqual([r["uuid"] for r, _, _ in trailing], [notice_uuid, reminder["uuid"]])
        message, _, _, _ = life.terminal_record(_jsonl_records([error, notice, reminder]),
                                                dict(failure, event_name="Stop"))
        self.assertEqual(message["uuid"], reminder["uuid"])
        with self.assertRaisesRegex(ValueError, "not bound to this native terminal"):
            life.terminal_record(_jsonl_records([error, notice, dict(reminder, parentUuid=error_uuid)]), failure)

    def test_met_goal_requires_bound_stop_and_never_reopens_the_turn(self):
        sid, aid, gid, end = [str(uuid.uuid4()) for _ in range(4)]
        t = time.time() - 20
        reply = "✅ [任务完成] 验证完成"
        event = {"session_id": sid, "event_name": "Stop", "created_at": t + 1,
                 "message_hash": dispatch.digest(reply), "completed": protocol.completion_reported(reply)}
        base = {"sessionId": sid, "session_id": sid, "isSidechain": False}
        msg = dict(base, type="assistant", uuid=aid, timestamp=_iso(t),
                   message={"role": "assistant", "content": reply})
        status = dict(type="goal_status", met=True, condition="Verify", reason="Passed",
                      iterations=1, tokens=100, durationMs=125)
        goal = dict(base, type="attachment", attachment=status, uuid=gid, parentUuid=aid,
                    timestamp=_iso(t + 2))
        stop = dict(base, type="system", subtype="stop_hook_summary", hookErrors=[],
                    preventedContinuation=False, uuid=end, parentUuid=gid, timestamp=_iso(t + 3))

        def terminal(*items, source=event):
            return life.terminal_record(_jsonl_records(items), source)

        source, _, _, suffix = terminal(msg, goal, stop)
        self.assertEqual(source, msg)
        self.assertEqual([r[0] for r in suffix], [goal, stop])
        for bad in (dict(status, met=False), dict(status, met=1), dict(status, sentinel=True),
                    dict(status, iterations=False), dict(status, reason="")):
            with self.subTest(attachment=bad), self.assertRaises(ValueError):
                terminal(msg, dict(goal, attachment=bad), stop)
        for bad in (dict(goal, session_id=str(uuid.uuid4())), dict(goal, isSidechain=True),
                    dict(goal, parentUuid=end), dict(goal, uuid=aid)):
            with self.subTest(identity=bad), self.assertRaises(ValueError):
                terminal(msg, bad, stop)
        with self.assertRaises(ValueError):
            terminal(msg, goal, stop, source=dict(event, event_name="StopFailure"))
        with self.assertRaises(ValueError):
            terminal(msg, goal, dict(stop, preventedContinuation=True))
        with self.assertRaises(ValueError):
            terminal(msg, goal, stop, source=dict(event, message_hash=dispatch.digest("different")))
        with self.assertRaises(ValueError):
            terminal(dict(msg, message={"role": "assistant", "content": "Working"}), goal, stop,
                     source=dict(event, message_hash=dispatch.digest("Working")))
        more = dict(goal, parentUuid=gid, uuid=str(uuid.uuid4()))
        with self.assertRaises(ValueError):
            terminal(msg, goal, more, dict(stop, parentUuid=more["uuid"]))

    def test_goal_pause_notice_requires_api_wording_and_unique_identity(self):
        sid, aid, nid = (str(uuid.uuid4()) for _ in range(3))
        now = time.time()
        event = {"event_name": "StopFailure", "session_id": sid}
        source = {"type": "assistant", "sessionId": sid, "uuid": aid, "timestamp": _iso(now - 5),
                  "isSidechain": False, "isApiErrorMessage": True, "error": "rate_limit",
                  "message": {"role": "assistant", "content": [{"type": "text", "text": "API Error: 429"}]}}
        notice = {"type": "system", "subtype": "informational", "level": "notice", "isMeta": False,
                  "isSidechain": False, "sessionId": sid, "uuid": nid, "parentUuid": aid,
                  "content": "Goal paused · the request was rate limited · send a message to retry",
                  "timestamp": _iso(now - 4)}
        def terminal(*records):
            return life.terminal_record(_jsonl_records(records), event)[0]
        self.assertEqual(terminal(source, notice)["uuid"], aid)
        for text in ("Goal paused · paused manually by user", notice["content"] + " later",
                     "Goal paused after 3 automatic retries · unknown", "Goal paused · API error (example)"):
            with self.subTest(text=text):
                self.assertEqual(terminal(source, dict(notice, content=text))["uuid"], nid)
        for changed in (dict(notice, session_id=str(uuid.uuid4())), dict(notice, uuid=aid),
                        dict(notice, uuid="invalid")):
            with self.subTest(uuid=changed["uuid"]), self.assertRaisesRegex(ValueError, "not bound"):
                terminal(source, changed)
        with self.assertRaisesRegex(ValueError, "API error"):
            terminal(dict(source, isApiErrorMessage=False), notice)
        reminder = {"type": "user", "isMeta": True, "isSidechain": False, "sessionId": sid,
                    "uuid": aid, "parentUuid": nid, "timestamp": _iso(now - 90),
                    "message": {"role": "user", "content": life._GOAL_CONDITION_PREFIX + "test"}}
        with self.assertRaisesRegex(ValueError, "not bound"):
            terminal(source, notice, reminder)

    def test_v037_goal_paused_after_retries_and_pooled_403_backoff(self):
        sid = str(uuid.uuid4())
        now = time.time()

        # 1. 2.1.303 pauses /goal after its own retries: one warning notice, then turn_duration.
        error_uuid, notice_uuid = str(uuid.uuid4()), str(uuid.uuid4())
        error = {"type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": error_uuid,
                 "parentUuid": None, "timestamp": _iso(now - 10), "isApiErrorMessage": True, "error": "server_error",
                 "message": {"role": "assistant", "content": [{"type": "text", "text": "API Error: 502"}]}}
        notice = {"type": "system", "subtype": "informational", "level": "warning", "isMeta": False,
                  "isSidechain": False, "sessionId": sid, "uuid": notice_uuid, "parentUuid": error_uuid,
                  "timestamp": _iso(now - 10),
                  "content": "Goal paused after 3 automatic retries · the API was unavailable or the connection"
                             " dropped · send a message to continue"}
        duration = {"type": "system", "subtype": "turn_duration", "isMeta": False, "isSidechain": False,
                    "sessionId": sid, "uuid": str(uuid.uuid4()), "parentUuid": notice_uuid,
                    "timestamp": _iso(now - 9), "durationMs": 1000}
        failure = {"event_name": "StopFailure", "session_id": sid}
        message, _, _, trailing = life.terminal_record(_jsonl_records([error, notice, duration]), failure)
        self.assertEqual(message["uuid"], error_uuid)
        self.assertEqual([r["uuid"] for r, _, _ in trailing], [notice_uuid, duration["uuid"]])
        message, _, _, _ = life.terminal_record(_jsonl_records([error, notice]), failure)
        self.assertEqual(message["uuid"], error_uuid)
        # Only on StopFailure, only Claude's own wording, only chained to the error.
        message, _, _, _ = life.terminal_record(_jsonl_records([error, notice, duration]), dict(failure, event_name="Stop"))
        self.assertEqual(message["uuid"], notice_uuid)
        for changed in (dict(notice, content="Goal paused after many retries · go"), dict(notice, level="error"),
                        dict(notice, isMeta=True), dict(notice, content="Goal paused after 3 automatic retries"
                                                                         " · " + "x" * 600)):
            message, _, _, _ = life.terminal_record(_jsonl_records([error, changed, duration]), failure)
            self.assertEqual(message["uuid"], notice_uuid)
        with self.assertRaisesRegex(ValueError, "not bound to this native terminal"):
            life.terminal_record(_jsonl_records([error, dict(notice, parentUuid=None), duration]), failure)

        # 2. Pooled 403: progress since the last continuation restarts the friction ladder.
        def attempt(at, source_at):
            return {"phase": "native_received", "attempted_at": at, "error_kind": "claude_billing",
                    "native_proof": {"event": {"event": {"created_at": source_at}}}}
        msg = "Please run /login · API Error: 403 Station: No active subscription found for this group"
        backoff = herdr_guard.claude_retry_backoff_seconds
        prior = [attempt(now - 700, now - 760), attempt(now - 300, now - 360)]
        self.assertEqual(backoff(prior, error_kind="claude_billing", error_message=msg), 600.0)
        self.assertEqual(backoff(prior, error_kind="claude_billing", error_message=msg, failed_at=now), 60.0)
        # The newest continuation failed again within seconds: one step up.
        self.assertEqual(backoff(prior, error_kind="claude_billing", error_message=msg, failed_at=now - 290), 180.0)
        # Both continuations failed without progress: full ladder.
        stuck = [attempt(now - 330, now - 360), attempt(now - 300, now - 320)]
        self.assertEqual(backoff(stuck, error_kind="claude_billing", error_message=msg, failed_at=now - 290), 600.0)
        # History without the original event time keeps the original ladder.
        unknown = [dict(stuck[0], native_proof=None), stuck[1]]
        self.assertEqual(backoff(unknown, error_kind="claude_billing", error_message=msg, failed_at=now - 290), 600.0)
        self.assertEqual(backoff([], error_kind="claude_auth", error_message=msg, failed_at=now), 60.0)
        self.assertEqual(backoff(prior, error_kind="claude_429", failed_at=now), 30.0)

    def test_v037_absorbed_human_stop_with_display_metadata_between_stop_hooks(self):
        # stata w1:p6 12-10 02:47Z: 2.1.303 writes the five display metadata
        # records between the Stop hooks; terminal_record returns them last.
        sid = str(uuid.uuid4())
        native_uuid, msg_uuid = str(uuid.uuid4()), str(uuid.uuid4())
        att1, att2, att3 = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        sum_uuid, dur_uuid, away_uuid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        now = time.time() - 60.0

        def hook(uid, parent, at):
            return {"type": "attachment", "isSidechain": False, "sessionId": sid,
                    "uuid": uid, "parentUuid": parent, "timestamp": _iso(at),
                    "attachment": {"type": "hook_success", "hookEvent": "Stop", "exitCode": 0, "toolUseID": "t1"}}

        rows = [
            {"type": "assistant", "isSidechain": False, "sessionId": sid, "uuid": msg_uuid,
             "parentUuid": native_uuid, "timestamp": _iso(now), "version": "2.1.303", "cwd": "/tmp/demo",
             "userType": "external", "entrypoint": "cli",
             "message": {"role": "assistant", "content": [{"type": "text", "text": "本轮完成"}]}},
            hook(att1, msg_uuid, now + 0.2),
            {"type": "last-prompt", "sessionId": sid, "leafUuid": msg_uuid},
            {"type": "ai-title", "sessionId": sid, "aiTitle": "测试会话标题"},
            {"type": "mode", "sessionId": sid, "mode": "normal"},
            {"type": "permission-mode", "sessionId": sid, "permissionMode": "bypassPermissions"},
            {"type": "atis-latch", "sessionId": sid, "atis": ""},
            hook(att2, att1, now + 0.5),
            hook(att3, att2, now + 2.1),
            {"type": "system", "subtype": "stop_hook_summary", "isSidechain": False, "sessionId": sid,
             "uuid": sum_uuid, "parentUuid": att3, "timestamp": _iso(now + 4.3),
             "preventedContinuation": False, "hookErrors": [], "stopReason": "",
             "hookAdditionalContext": [], "toolUseID": "t1"},
            {"type": "system", "subtype": "turn_duration", "isSidechain": False, "sessionId": sid,
             "uuid": dur_uuid, "parentUuid": sum_uuid, "timestamp": _iso(now + 4.4)},
            {"type": "system", "subtype": "away_summary", "isSidechain": False, "isMeta": False,
             "sessionId": sid, "uuid": away_uuid, "parentUuid": dur_uuid, "timestamp": _iso(now + 20.0),
             "content": "目标是交付可直接使用的结果", "version": "2.1.303", "cwd": "/tmp/demo",
             "userType": "external", "entrypoint": "cli", "gitBranch": "main", "slug": "demo-slug"},
        ]
        records = _jsonl_records(rows)
        event = {"event_name": "Stop", "session_id": sid, "created_at": now + 4.0}
        message, offset, _, trailing = life.terminal_record(records, event)
        self.assertEqual(message["uuid"], msg_uuid)
        after = [r for r in records if r[1] > offset]
        self.assertEqual(len(trailing), len(after))
        self.assertNotEqual(trailing, after)  # same records, terminal_record order

        proof = {"queue_removed_at": now - 30.0, "offset": -1, "native_uuid": native_uuid,
                 "arrival_at": now - 30.0, "original_prompt": {"event": {"created_at": now - 30.0}}}

        def trailing_error(given):
            try:
                life.absorbed_human_terminal(records, proof, message, offset, event, given)
            except ValueError as exc:
                return str(exc)
            return None

        unclassified = "Absorbed human terminal has unclassified trailing records"
        self.assertNotEqual(trailing_error(trailing), unclassified)
        # A record terminal_record did not classify still holds the turn.
        self.assertEqual(trailing_error(trailing[:-1]), unclassified)

    def test_v037_completed_stop_continued_in_rollover_never_reopens(self):
        sid, next_sid = str(uuid.uuid4()), str(uuid.uuid4())
        aid, sum_id, dur_id, away_id, cron_id = [str(uuid.uuid4()) for _ in range(5)]
        t = time.time() - 30
        reply = "✅ [任务完成] 验证完成"
        event = {"session_id": sid, "event_name": "Stop", "created_at": t + 2,
                 "message_hash": dispatch.digest(reply), "completed": protocol.completion_reported(reply)}
        base = {"sessionId": sid, "session_id": sid, "isSidechain": False}
        msg = dict(base, type="assistant", uuid=aid, timestamp=_iso(t),
                   version="2.1.303", cwd="/tmp/demo", userType="external", entrypoint="cli",
                   message={"role": "assistant", "content": reply})
        stop = dict(base, type="system", subtype="stop_hook_summary", hookErrors=[],
                    preventedContinuation=False, uuid=sum_id, parentUuid=aid, timestamp=_iso(t + 1))
        dur = dict(base, type="system", subtype="turn_duration", uuid=dur_id, parentUuid=sum_id,
                   timestamp=_iso(t + 1.1), durationMs=1000)
        away = dict(base, type="system", subtype="away_summary", isMeta=False, uuid=away_id,
                    parentUuid=dur_id, timestamp=_iso(t + 5), content="已完成本轮校验",
                    version="2.1.303", cwd="/tmp/demo", userType="external", entrypoint="cli")
        cron = dict(base, type="attachment", attachment={"type": "session_cron_carry", "tasks": []},
                    uuid=cron_id, parentUuid=away_id, timestamp=_iso(t + 10))
        cost = {"type": "cost-state", "sessionId": sid, "totalCostUSD": 1.25}
        roll = {"type": "continued-in", "timestamp": _iso(t + 11),
                "sessionId": sid, "continuedInSessionId": next_sid}

        def terminal(*items, source=event):
            return life.terminal_record(_jsonl_records(items), source)

        source, _, _, suffix = terminal(msg, stop, dur, away, cron, cost, roll)
        self.assertEqual(source["uuid"], aid)
        self.assertEqual([r[0] for r in suffix], [stop, dur, away, cron, cost, roll])
        # Also works without session_cron_carry / away_summary.
        source2, _, _, _ = terminal(msg, stop, dur, cost, roll)
        self.assertEqual(source2["uuid"], aid)
        # Never accepted on StopFailure (returns continued-in record so mainline check rejects it).
        self.assertEqual(terminal(msg, stop, dur, away, cron, cost, roll,
                                  source=dict(event, event_name="StopFailure"))[0]["type"], "continued-in")
        # Never accepted for an incomplete reply.
        incomplete = dict(msg, message={"role": "assistant", "content": "Still working"})
        with self.assertRaisesRegex(ValueError, "independently completed Stop reply"):
            terminal(incomplete, stop, dur, away, cron, cost, roll,
                     source=dict(event, message_hash=dispatch.digest("Still working"), completed=False))
        # Rejects malformed rollover identity / extra keys / backward timestamp / broken cron chain.
        for bad_roll in (dict(roll, continuedInSessionId=sid),
                         dict(roll, continuedInSessionId="not-a-uuid"),
                         dict(roll, sessionId=next_sid),
                         dict(roll, extra=True)):
            with self.subTest(roll=bad_roll):
                self.assertEqual(terminal(msg, stop, dur, away, cron, cost, bad_roll)[0]["type"], "continued-in")
        with self.assertRaisesRegex(ValueError, "outside this native terminal"):
            terminal(msg, stop, dur, away, cron, cost, dict(roll, timestamp=_iso(t + 9)))
        with self.assertRaisesRegex(ValueError, "not bound to this native terminal"):
            terminal(msg, stop, dur, away, dict(cron, parentUuid=dur_id), cost, roll)
        # session_cron_carry without continued-in is not drained.
        self.assertEqual(terminal(msg, stop, dur, away, cron)[0]["type"], "attachment")


if __name__ == "__main__":
    unittest.main()
