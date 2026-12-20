# Changelog

## 0.3.24

- Persist verified AGY image witnesses across observer restarts and raise explicit coverage alerts (`integrations/herdr/guard/ccc_herdr_agy.py`, `tests/test_herdr_agy_image.py`, `tests/test_herdr_agy_restart.py`, 228 AGY unit tests):
  - **Boot-scoped persistent image witness store**: Save verified AGY image attestations to user-private `herdr-agy-images-v1.json` + `.herdr-agy-images-v1.key` (`0700` dir / `0600` regular single-link files, HMAC-verified, bounded to 1 MiB / 128 entries per host, no prompts/argv/transcripts/env) and re-verify kernel image identity, process birth, foreground PTY, unique SID lock, log, and transcript continuity on observer restart within the same OS boot so CLI self-updates followed by CCC upgrades/restarts never drop attested panels to read-only.
  - **Explicit coverage gap alerting**: Count uncovered/unlinked AGY panels (`no_verified_foreground`, `not_attested`, image continuity errors) in `agy_524.attention_required` instead of reporting silent zero attention, and surface `image_store` health plus per-panel `witness_saved` status.

## 0.3.23

- Add evidence-backed local relay 502 continuation (dual-stage transport allowlist and bounded transient route verification) with shared 502/524 backoff (`integrations/herdr/guard/ccc_herdr_agy.py`, `tests/test_herdr_agy.py`, `tests/test_herdr_agy_reconcile.py`, `tests/test_herdr_agy_timeout.py`, `tests/test_herdr_agy_relay.py`, 215 AGY unit tests):
  - **Dual-stage 502 classification**: Share classification across both `generating and executing` and `pre-invocation hook: context summarization` terminal error cards for legacy TLS EOF, exact `Remote end closed connection without response`, and config-driven local relay 502 templates carrying a 32-char lowercase hex `request_id`.
  - **Strict relay log verification (Plan A)**: Independently read rotated relay JSONL files (current + `.1`–`.3`, up to 32 MiB each, checking global `request_id` uniqueness and rotation stability) to verify matching leader PID, model `POST` (`streamGenerateContent`/`generateContent`), local `502`, zero partial response bytes, phase timings, and clock alignment. Admit only the exact 7 transport error classes (`RemoteDisconnected`, `ConnectionResetError`, `ConnectionAbortedError`, `BrokenPipeError`, `TimeoutError`, `timeout`, `SSLEOFError`) after verified routing (`tls_handshake`/`request_send`/`response_headers`), and strictly separate transient pre-TLS route checks (`connection_not_visible`, `controller_timeout`, `route_deadline`, capped at 3 consecutive retries per SID before model progress) while blocking forbidden/unknown/unproven routes with panel `attention_required`.
  - **Shared backoff & v1 ledger compatibility**: Share consecutive backoff (`15–20`, `30–40`, `60–80`, `120–150`, `300–330` s with error-anchored stagger on the configured profile) across 502 and 524 failures until `MODEL DONE`, keep v1 ledger `kind` rollback-safe while recording `failure_kind`, and keep all relay prefixes/paths strictly in local `guard_config["agy_relay"]`.

## 0.3.22

- Fix Darwin AGY image attestation for Mach-O executables without an optional `LC_UUID` load command (`integrations/herdr/guard/ccc_herdr_agy.py`, `tests/test_herdr_agy_image.py`):
  - Require a nonzero kernel `p_uniqueid` (and retain the full 56-byte `proc_uniqidentifierinfo` record, `csops` `CDHash`, `codesign --verify --strict`, and `proc_regionwithpathinfo` vnode/link checks) instead of rejecting binaries whose `p_uuid` is 16 zero bytes, allowing live `agy.real` processes to attest (`attested`) for future self-update `ENOENT` recovery.
  - Add `test_real_darwin_image_without_lc_uuid` compiling and unlinking a real `-Wl,-no_uuid` signed Mach-O binary on macOS.

## 0.3.21

- Refactor AGY continuation into a resilient, self-healing state machine with AnyRouter consecutive-524 backoff and post-update image continuity (`integrations/herdr/guard/ccc_herdr_agy.py`, `+5` new test modules, 200 AGY unit tests):
  - **Self-healing deduplication & supersession**: Share `SID + trajectory + native failure index` tracking across Herdr and pure-`cmux`; reconcile original receipts via original logs and continuous transcripts first, then retire prior pending attempts to `native_observed` / `superseded` (with zero sends on the reconciliation cycle) once an independent newer submission reaches model completion or a screen-matched native failure under exited/replaced PID proof.
  - **Structured `Sending (...)` parser & bounded card folding**: Tolerate field reordering and verified zero-valued extensions (`tags`, `files`, `images`, `attachments`) alongside `items=1, media=0` while rejecting duplicate/conflicting/unknown keys; bound wrapped card reconstruction (up to 8 body lines, 3 ID lines) and recheck before write.
  - **Self-update `ENOENT` image continuity**: Allow processes previously signature-verified in the running observer to continue after CLI self-updates unlink the old binary path when kernel image identity, process birth, foreground PTY, unique SID lock, and transcript continuity all remain intact (single foreground process required for pure-`cmux`; read-only fallback otherwise).
  - **Consecutive-524 error-anchored backoff with stagger (integrating P2 `cooldown.patch`)**: For Herdr AnyRouter generation/summary 524 failures when prior backoff `> 0`, anchor cooldown at the verified log error timestamp and stagger by `0..min(30, delay//3)` s (`15–20`, `30–40`, `60–80`, `120–150`, `300–330` s), keeping first-error recovery immediate and resetting on `MODEL DONE`, while retaining `_receipt_cycle()` hook intact.

## 0.3.20

- Add opt-in zero-input AGY historical receipt reconciliation (`_receipt_cycle` in `integrations/herdr/guard/ccc_herdr_agy.py`, `tests/test_herdr_agy_reconcile.py`):
  - Reconcile explicitly pinned historical `submitted` AGY ledger entries across process generations (via local-only `guard_config["agy_receipt_repair"]`, disabled by default when absent) by independently verifying original failure, original log submit, transcript position, wire window, and single-input proof — skipping all Herdr and `cmux` AGY send paths (including survey keys) during the reconciliation cycle while preserving original ledger entries and never replaying historical cards.

## 0.3.19

- Fix AGY native receipt reconciliation, survey dismissal key transport, and expanded receipt lookback (`ccc_herdr_agy`, `tests/test_herdr_agy`, `tests/test_cmux_agy`):
  - Recognize the exact `I/server.go Sending (items=1, media=0, tags=0)` native log prefix so valid AGY continuations are no longer vetoed into permanent `pending_no_replay`.
  - Send AGY survey dismissal as a single-byte digit key (`0`) rather than bracketed paste (1 byte vs 13 bytes under bracketed paste mode), and recheck screen/policy/foreground before pure-`cmux` survey reservation without same-cycle prompt follow-up.
  - Expand transcript lookback up to `4 MiB` (leaving normal `512 KiB` scans unchanged) strictly for reconciling an existing submitted pending attempt's exact native receipt while denying competing transcript/log inputs across the full wire window and never using expanded reads for human supersession.
- Harden Codex stranded-queue echo verification and cursor-trailing whitespace handling (`ccc_codex_queue`, `cmux_codex_watch`, root & `integrations/herdr/runtime`, `tests/test_codex_queue_boundaries`):
  - Keep `awaiting_echo` until the complete echoed draft is verified (Edit ACK alone cannot authorize a later identical draft); retire attempts on explicit trailing spaces, faint/hidden blanks, or confirmed cursor displacement so matching text later cannot re-authorize them.

## 0.3.18

- Enforce continuous draft ownership, bounded post-Edit paint polling, and exact `⇧←` default queue-edit keybinding support for Codex stranded-queue recovery across standalone `cmux`, embedded Herdr runtime, and paired runtime (`ccc_codex_queue`, `cmux_codex_watch`):
  - Revoke any pending `edited` queue attempt (`draft_changed`) as soon as an observed full composer frame diverges or clears — even while paused, throttled, or waiting on provider cooldown — so manually retyping the same text later can never reclaim a revoked attempt.
  - After an acknowledged `Edit` key, poll up to three read-only frames (`150 ms`, `100 ms`, `200 ms`) when the original queued entry and empty composer remain intact under valid identity and authorization, without ever sending a second `Edit` key or submitting if the draft diverges, the queue never clears, or an acknowledgement is lost.
  - Recognize exact ordinary queue edit hint `⇧←` on complete frames while preserving `Alt+Up`, retiring attempts if the edit hint changes, and refusing any key on pending steers without an edit hint.
  - Expand `tests/test_codex_queue_boundaries.py` (12 tests) and add `tests/test_codex_queue_binding.py` (7 tests).

## 0.3.17

- Harden Codex stranded-queue edit and submit boundaries across standalone `cmux`, embedded Herdr runtime, and paired runtime (`ccc_codex_queue`, `cmux_codex_watch`):
  - Add strict `queue_header_rows()` and `queue_frame()` validation requiring a single complete queued entry, an explicit native edit hint (`alt/⌥ + up/↑ to edit last queued message`) directly following the entry, full single-line composer draft, exact cursor column, and recognized footer (failing closed on multi-line queued drafts or Codex `0.177.3` queues without an edit hint).
  - Permanently retire attempts whose composer draft diverges (`draft_changed` via `QueueDraftChanged`) across restarts, stop reclaiming legacy `unconfirmed` records, keep lost Enter acknowledgements in `submitting` without replay, and only release `Edit` on a proven pre-I/O refusal (`edit_refused`).
  - Enforce shared `server_floors` / provider deadlines for standalone loopback `409` queued recovery, re-inspect the entire composer immediately before sending keys, and bind paired `_provider_retry_gate(..., queue_origin=...)` to the original native turn before reserving `Enter` so session-ID switches never charge the new SID's budget.
  - Add `tests/test_codex_queue_boundaries.py` covering both root and embedded runtime layouts with real temporary ledgers.

## 0.3.16

- Extend conversation-only remote compaction cooldown continuation (`compaction_cooldown`, 1–3600 s per-session wait) to recognize exact proxy DNS (`proxyconnect tcp: dial tcp: lookup <dns>: no such host`) and same-upstream SOCKS EOF (`socks connect tcp <ipv4>:<port>-><upstream>:443: EOF`) failures across both `Herdr` and standalone `cmux` guards (`ccc_provider_retry`, `ccc_herdr_codex`, `cmux_codex_watch`, `ccc_codex_queue`):
  - Enforce case-sensitive `/v1/responses` endpoint matching independent of model names, valid IPv4/port/443 upstream matching for SOCKS EOF, recursion-safe JSON envelope parsing, and fail-closed `native_failure_veto` whenever contrary HTTP status evidence (`http_status_code` / `httpStatusCode`, including streaming connection/disconnect errors) is present.
  - Honor `compaction_cooldown` preview/budget pacing in `ccc_herdr_codex` without consuming retry attempts before deadline expiry or blocking unrelated sessions.
  - Align standalone `cmux` watcher and queue recovery (`cmux_codex_watch`, `ccc_codex_queue`) with official Apple Silicon / Intel Darwin `codex` binary argv names (`CODEX_NATIVE_NAMES`), Codex `0.177.3` composer borders, default model status, and `/goal resume` command-hint verification, plus original-writer `compact_blocked_goal()` fallback when native compaction failures omit a `Turn error` log and post-paste `before_enter` re-verification.

## 0.3.15

- Respect already-committed same-provider server retry deadlines (`server_floors`) for ordinary Codex `stream` disconnects via read-only `check_server_floor()` across both `cmux` and `Herdr` guards (`ccc_provider_retry`, `cmux_codex_watch`, `ccc_herdr_codex`), revalidating during preview, pre-write, and fallback without opening or consuming retry budgets (eliminating early stream sends during active `Retry-After` windows while leaving Goal, queue, compaction, AGY, and unrelated providers unchanged).
- Verify phase-absent B50 short-check `OK` replies in `ccc_private_check` strictly when backed by a closed `simple_history`, exact matching native completed mirror (`id`, `turn_id`, `session_id`, `status == "completed"`, single `"OK"`), and error-free `task_complete`, while retaining the legacy `final_answer` path.

## 0.3.14

- Support loopback upstream HTTP `409` continuation and unify native `429` short-message / `Retry-After` handling across both `cmux` and `Herdr` Codex guards (`cmux_codex_watch`, `ccc_provider_retry`, `ccc_codex_queue`, `ccc_codex_goal`, `ccc_observation`, `ccc_private_check`, `ccc_herdr_codex`, `ccc_recovery_progress`, `ccc_recovery_progress_runtime`):
  - Recognize loopback Responses endpoint upstream `409` failures strictly bound to the full upstream failure notice and original turn (ordinary conflicts remain fail-closed; Goal mode uses `/goal resume`, standard mode sends `任务请继续`).
  - Fix short `429` wording recognition in queued-text recovery, honor native `Retry-After` floors, preserve original SID single-shot delivery and adjacent-pane drafts, and expand unit regression coverage (`+11` test modules, 14/14 isolated dual-pane Herdr + cmux bridge cases verified).

## 0.3.13

- Make AGY continuation resilient to in-place Antigravity CLI self-updates (`ccc_herdr_agy`, `ccc_herdr_guard`):
  - Recognize running pre-update AGY binaries renamed in-place to `<agy_binary>.<10-20digits>.old` inside the exact same directory (`is_agy_executable_path`, across both Herdr/handoff-import and pure `cmux` discovery) while accepting `argv[0] == agy_binary`.
  - Authenticate auto-updated AGY binaries whose inode/size differs from static `agy_pin` via cached macOS `codesign --verify --strict` + `TeamIdentifier=EQHXZ8M8AV` / `Identifier=cli` verification (`_verify_agy_binary`), rejecting unsigned or tampered executables while preventing total AGY coverage blackouts after CLI self-updates.

## 0.3.12

- Extend AGY `Error 524` / config-pinned `Error 502` SSL EOF continuation in `ccc_herdr_agy`:
  - Prove exhausted `generation_502_eof` retry chains after a closed, independently paired historical non-EOF 502 error (`_eof_retry_evidence`, verifying paired errorreport records, subsequent `SYSTEM_MESSAGE` + `MODEL DONE` progress, and all 8 retry checkpoints), plus aligned 32 MiB `tail()` boundary preservation and `_recorded_502` receipt reconciliation.
  - Add pure `cmux` (non-Herdr) AGY pane continuation (`screen_plain`, `screen_survey_plain`, `_step_cmux_agy`), strictly excluding `discovery_excluded_surface_ids` (zero overlap with Herdr), verifying exact `agy_binary` + `agy_pin` + kernel `presence/<sid>.lock` + `cli-*.log` + `transcript.jsonl`, and sharing `herdr-agy-input-ledger.json` single-shot dedup & backoff.

## 0.3.11

- Fix three live AGY recovery edge cases in `ccc_herdr_agy`:
  - Handle Ink word-wrap space drops across multi-line red error cards (`_match_wrapped_card`, e.g. `protocol\n(_ssl.c:1129)` or space-wrapped 524/502 cards) while preserving exact full-string `match_allowed()`.
  - Safely dismiss AGY's exact 2-line CLI experience survey (`How's the CLI experience so far? Help us improve:` / `[1] Good  [2] Fine  [3] Bad  [0] Skip`) via a single `0` key ONLY when immediately preceded by a proven allowlisted error card (`survey_dismissed`), so the next cycle recovers on the normal empty composer while all other prompts/dialogs remain fail-closed.
  - Scan past earlier queued human `USER_INPUT` turns in `receipt()` when confirming `任务请继续`, and retire superseded pending attempts (`superseded()`) to `native_observed` once a newer human turn and completed model turn advance the same conversation, preventing permanent `pending_no_replay` wedges.

## 0.3.10

- Support opt-in config-pinned `Error 502` SSL EOF (`EOF occurred in violation of protocol (_ssl.c:<digits>), Status: UNAVAILABLE, Details: []`) on `generating and executing` in `ccc_herdr_agy` (`kind="generation_502_eof"` via local `guard_config["agy_502_eof_prefixes"]`), defaulting to empty so public installs remain restricted to the two built-in `Error 524` entries and unrelated services' 502/503/429/403 errors remain fail-closed.

## 0.3.9

- Fix AGY 524 recall gaps discovered during live multi-hour production runs (`ccc_herdr_agy`, `ccc_herdr_guard`, `ccc_herdr_production187`):
  - Proven multi-524 sequence support (`_progress_between_failures`) when background `SYSTEM_MESSAGE` / subagent wakeups occur without a new user `SEND_USER_CASCADE_MESSAGE_LATENCY` submit (recovering `[submit, error+, error]` chains while keeping fail-closed step/timestamp verification).
  - Support AGY's native idle status tray (background timer / task / subagent / Swarm bullet lines between the empty composer and footer) and `· N task(s) · /tasks` / `· N subagent(s)` footer suffixes (fixing false `draft_or_unknown` / `busy_or_dialog` holds), plus exact skipping of AGY's yellow `N artifact(s) · /artifact to review` banner directly above the top composer rule.
  - Expand `cli-*.log` lookback up to `32 MiB` when `4 MiB` of telemetry noise hides a preceding `submit` behind a live 524 error or hides a pending continuation's native receipt.
  - Full `PROC_PIDLISTFDS` descriptor enumeration for multi-process AGY groups (`_fd_inventory`, blocking unknown fd evidence, `/dev/tty` aliases, and readable child PTY descriptors like `fd 10`), `guard.agy_ledger_required` missing-ledger protection across restarts, and restricting the `--handoff-import` single-`fd 0` exception strictly to the pinned `agy_binary`.

## 0.3.8

- Authenticate imported PTYs after Herdr `0.9.5+` `--handoff-import` server upgrades inside `terminal_program_observation` (`ccc_herdr_guard`) using Darwin kernel `/dev/ptmx` master-to-slave descriptor proof (verifying shell `ppid == 1`, `shell_birth < server_birth`, shell `fd 0/1`, unique server `/dev/ptmx` master, and foreground leader `fd 0` since `agy.real` redirects `fd 1/2` to `cli-*.log`), restoring full AGY coverage on hot-upgraded Herdr sessions.
- Allow AGY foreground process groups that include descendant MCP/helper subprocesses (`ccc_herdr_agy.select_agy_process`) when there is exactly one `agy_binary` group leader (`pid == foreground_pgid`) and every sibling in the group is verified as its same-UID strict descendant, while rejecting unrelated or non-descendant processes and pinning the single leader generation in `herdr-agy-input-ledger.json`.

## 0.3.7

- Add opt-in Antigravity CLI (`agy.real`) continuation under authenticated Herdr panes (`--agy-524 <AGY_BINARY>`, default off for public installs) with a strict 2-entry `Error 524 Origin Time-out` allowlist (`pre-invocation hook: context summarization` and `generating and executing`), fixed continuation prompt `任务请继续`, independent ledger (`herdr-agy-input-ledger.json`), and native `USER_INPUT` + `SEND_USER_CASCADE_MESSAGE_LATENCY` receipt verification (`ccc_herdr_agy`, `ccc_herdr_production187`, `manage.py`).
- Enforce fail-closed ANSI viewport & provenance checks (red error card, matching `Error ID`, empty idle `? for shortcuts` composer, refusal of `esc to cancel`, interactive `Question`/selection modals, user drafts, and all non-allowlisted errors), accept Herdr `agent_status='done'` alongside `('unknown', 'idle', None)`, use a 4 MiB append-checked `cli-*.log` tail tolerant of benign telemetry noise while blocking concurrent submit/error/veto writes, and apply `(15, 30, 60, 120, 300)s` consecutive-524 backoff per session resetting only on proven same-file `MODEL` `PLANNER_RESPONSE`/`GENERIC` `DONE` progress.

## 0.3.6

- Escalate the Claude high-friction backoff ladder (`401` / `402` / `403`, e.g. pooled-gateway `No active subscription found for this group`) only for continuations that failed again within `90s` (`CLAUDE_FRICTION_PROGRESS_SECONDS`) of their own submission, so one bad pooled key after real progress is retried after `60s` instead of `600s`–`900s`; accept `Goal paused after N automatic retries · ` warnings (strictly scoped to known API-failure wordings) and standalone pause notices after a `StopFailure`; and compare absorbed-human trailing records in file order when `2.1.303` interleaves Stop bookkeeping with display metadata in `ccc_herdr_lifecycle`.
- Read native Codex Responses HTTP `429` `Retry-After` deadlines strictly read-only from `logs_2.sqlite` (`?mode=ro`, `PRAGMA query_only=ON`, `50ms` / `80,000`-step budget) with WAL-safe late-flush promotion and bounded consecutive Herdr `429` local backoff without creating intents during cooldown preview (`ccc_herdr_codex`, `ccc_provider_retry`).
- Validate cross-tab single-Codex foreground moves (`HERDR_TAB_ID != pane.tab_id`) against the private peer `session.snapshot` (`_moved_codex`), extend final pre-send `api snapshot` placement checks to all Codex panes, and preserve pending-attempt reconciliation when moved-pane thread readers are temporarily unavailable.
- Recognize completed Claude `2.1.303` trailing `goal_status` (`met: true`) attachments and `continued-in` (+ `session_cron_carry` / `cost-state`) session-rollover markers strictly on independently completed `Stop` turns (`continuation_eligible: false`, never reopening held evidence or `StopFailure` turns) in `ccc_herdr_lifecycle`.
- Record per-stage monotonic durations (`recent_five_stage_timings`, `slowest_stage`, `failed_stage`) inside `cycle_metrics` (`ccc_herdr_production187`), re-verify surface placement under config lock for confirmed `--allow-non-codex` targets (`cmux_codex_watch`), and re-read whole-second-timestamp transcripts to avoid stale HFS+ B50 completion cache hits (`ccc_private_check`).

## 0.3.5

- Resume error-free stalled Codex `0.164+` Goals (`Goal stalled (/goal resume)`, `status in {"blocked", "stalled"}` with `task_complete(error=None)`) via `/goal resume` (`route="goal_resume"`) with bounded anti-spin backoff (`30s`–`600s` across repeated re-stalls within `30m`), while keeping `Goal paused` fail-closed.
- Remove the false `24h` turn-age cutoff in `ccc_herdr_codex`, authenticate `codex resume <sid>` prior-turn ownership (`at < born`) and trailing `thread_settings_applied` events, recover non-user `turn_aborted` (`■ Conversation interrupted`) turns while rejecting user Ctrl-C interrupts, and preserve multiline bare-prompt (`›\n  ...`) composer drafts.
- Preserve active session `start`, `prompt`, `prompt_history`, and open-turn `UserPromptSubmit` state (`native_turn_open`) across in-session Claude Code `SessionStart` (`source == "compact"`) events, raise `MAX_JOURNAL` to `128 MiB`, and exempt verified mainline `isCompactSummary` (`isVisibleInTranscriptOnly: true`) user records from superseding `<task-notification>` boundaries in `ccc_herdr_lifecycle`.
- Upstream non-retryable terminal guards for Anthropic Safeguards (`articles/15363606`, `articles/16049681`, `safeguards flagged/stopped`, `can't respond to this message with Opus` -> `safeguard_15363606`), disabled relay keys (`API key is disabled` -> `api_key_disabled`, `provider_blocked: true`), and explicit unfenced completion markers (`✅ [任务完成]`, `[DONE:...]`, completion report with trailing advisory footer), and authenticate Herdr `0.9.5+` `--handoff-import` server processes and Homebrew Cellar binaries during dynamic session discovery.
- Judge a Claude `Stop` without a prompt binding, as before `0.3.5`, when its kept prompt predates the latest in-session compaction and its native record has left the 4 MiB tail (the kept prompt's collaboration hold still applies); bind typed slash commands (`/loop 5m ...`) to their recorded `<command-name>` wrapper on direct receipt; and accept Claude Code `2.1.303` absorbed-human chains with `PostToolUse` / `PostToolUseFailure` Hook results, prompt snapshots and earlier absorbed prompts, `/goal` pause notices with the restated goal condition after a `StopFailure`, leaving a git worktree, and `[1M]` requested-model variants in `ccc_herdr_lifecycle`.
- Resolve Claude Code `2.1.x` system-sourced queued turns (`isMeta: true`, `promptSource: "system"`, `turnOrigin` in `scheduled` / `task_notification` / `task-notification` / `peer`), priority-ordered queue consumption, `popAll` composer recalls, legacy `remove` (`reason: null`) mid-turn absorptions, and optional `sessionId` on `api-request-shape` display records in `claude_provider_native_evidence`.

## 0.3.4

- Detect Codex processes holding multiple concurrent primary CLI thread locks (`source == "cli"`) without a selector, reporting `multiple_primary_cli_threads_open_without_selector` (`phase: "multi_primary_held"`, `attention_required: false`) while preserving fail-closed input safety.
- Cap cold compaction catch-up budgets (`16 MiB` / `0.35s` per cycle, `8 MiB` per panel) to prevent rollout catch-up spikes from pushing steady-state guard cycles above `5.0s`.
- Block automatic `"继续"` retries when Claude Code stops on safeguards/AUP message refusals or context-window overflow (`claude_safeguards_or_context_limit_held`), and unify `StopFailure` source hash verification (`enum_only`, `exact_text`, `enum_and_exact_details`) across `claude_provider_native_evidence`.

## 0.3.3

- Accept Claude `2.1.303+` `prompt_snapshot` and `hook_non_blocking_error` (`Stop`) bookkeeping records after terminal assistant messages in both `ccc_herdr_lifecycle` and `claude_provider_native_evidence`, plus `cost-state` and `api-request-shape` display records.
- Extend `ccc_recovery_progress` post-receipt auditing to recognize Claude `2.1.303+` `stop_hook_summary`, `away_summary`, `compact_boundary` (`preservedSegment.headUuid` / `logicalParentUuid`), `isCompactSummary` turns, `<task-notification>` messages, `file-history-delta` and runtime context attachments (`prompt_snapshot`, `deferred_tools_record`, `deferred_tools_delta`, `agent_listing_delta`, `environment`, `instructions`, etc.).

## 0.3.2

- Handle out-of-order Claude `2.1.303+` `queued_command` attachments flushed after `queue-operation: remove` (`absorbed_mid_turn`), accept `file-history-delta` display records and optional tool-result `is_error` omissions across absorbed human turns, and support chained multi-subagent `task-notification` hooks (including optional `usage` telemetry) in `ccc_herdr_lifecycle`.

## 0.3.1

- Retire orphaned pre-I/O `intent` ledger entries (`input_operations == 0`, `wire_requests == 0`) to `prewrite_refused` across both Herdr Claude and Codex continuation loops, and mark unconfirmed attempts `native_superseded` when a newer human turn and assistant reply advance the same session, eliminating multi-day `original_input_pending` deadlocks after daemon restarts.
- Read Herdr Claude native user receipts forward from the original submission byte offset when transcript growth exceeds the 4 MiB tail window.
- Verify Claude Code `2.1.303+` session-titled upper composer borders (including CJK titles whose byte/character length differs from display column width) in both `cmux` and Herdr while preserving exact column-0 and bare-lower-border draft protection.
- Accept interleaved Claude `2.1.303+` display metadata (`last-prompt`, `ai-title`, `mode`, `permission-mode`, `atis-latch`, `pr-link`, `file-history-snapshot`), `away_summary` (`※ recap: ...` with `slug` on both `Stop` and `StopFailure`), `queue-operation: remove` (`absorbed_mid_turn`), `* Cooked/Churned/Cogitated for ... · done ...` timers, `Please run /login · API Error: 403 ...` banners and `* API error · Retrying in ... · attempt N/M` active countdowns across both `cmux` and Herdr.
- Add per-panel exponential retry backoff and `Retry-After` floor enforcement to Herdr Claude continuation (`15s`–`300s` on repeated transient/rate-limit failures; `60s`–`900s` on `401`/`403`/subscription/model rejections) and replace panel-cycle failed-turn heuristics with `(pane, session_id, turn_id)` deduplicated 5-round input-ledger attribution (`ccc-herdr-failed-turn-attribution-v2`).

## 0.3.0

- Introduce a shared CCC operator skill (`SKILL.md`), inline synthetic recovery illustration (`assets/hero-demo.svg`), social preview card (`assets/social-preview.png`) and complete English, Simplified Chinese and Traditional Chinese guides.
- Ship the portable multi-Herdr guard (`integrations/herdr`) with incremental cycle caching, initial cycle-window failed-turn accounting (superseded in `0.3.1` by per-turn input-ledger attribution), APFS across-reboot inode continuity and open Goal `user_message` recognition.
- Ship the offline Herdr v3 topology and session restoration tool (`integrations/herdr-restore`) with SHA-pinned native epoch witness support and Grok `updates.jsonl` / `.cwd` group verification.
- Distinguish non-retryable upstream model rejections (`model_not_served` HTTP 404/403) from retryable congestion, recognize `codex -p review` interactive sessions and native resume arguments, and require matching native failure before acting on network reconnect cards.
- Show pending work, verified enrollment feedback, `80x24` narrow-terminal layout and separate `b` / `N` 50-slot batch controls in `ccc tui`. Rate-limited rows in the public release show `provider deadline unknown` unless `state.json` carries a recorded server floor.
- Extend `scripts/check_public_content.py` (24 self-test cases) to inspect `SKILL.md` and `assets/*.svg` for external references and personal paths.

## 0.2.29

- Add explicit manual-route failover in anonymous reachability mode. Probe the actual selected fixed route, retain a healthy manual choice, and transfer the named service selector to its automatic child only after consecutive fresh failures and a newly verified replacement. Show actual manual protection before background candidate counts.
- Bind each check to live proxy identities, fixed dialers, the configured provider, selector edges and physical-interface generation. Reject conflicting global/provider names and recheck the user's current selection before the single selector update. HTTP 401/429/500 remain reachable; the live HEAD check rejects 403 and transport failure using fresh URL-specific Mihomo health, not a generic delay/alive flag.
- Share the four probe workers and prioritize the route carrying user traffic. Anonymous checks use no API key or model generation. Failover changes new connections without a Clash reload or connection deletion; existing streams retain their original path and broken remote streams use native retries.
- Preserve original B/b, sustained N, its existing gateways and journals, and fixed non-AnyRouter routing. Manual failover requires an explicit policy and does not activate for legacy response-mode configurations.

## 0.2.28

- Keep sustained N batches retryable after a connection failure before any request bytes are sent. Return a retryable 503 after durably completing the unused reservation, preserve the other waiting slots, and check every upstream reader for EOF before releasing the initial fifty requests. Finite batches and uncertain dispatched requests retain their existing limits.
- Show connection preparation, actual upstream activity and fixed transport diagnostics in N status. Preserve native reconnect and original-session continuation, the short request, tool/title exclusion, and the per-batch success gate.
- Add a separate, explicit one-shot repair for an idle old N listener whose entire accounting history proves no request was dispatched. Bind the complete historical job inventory, original listener, fifty native sessions and failed local 409 turns. Retain the old port and journal; record each paste and Enter before issuing it. Normal upgrades never invoke this repair automatically.
- Keep original B/b, automatic pause/Interrupt policy, native settings and network modules unchanged. Extend isolated native acceptance to reproduce the old connection refusal and recover the same fifty original CLI sessions.

## 0.2.27

- Make new N batches explicitly sustained: retain all 50 slots, inherit the provider's native HTTP and stream retries, and continue confirmed retryable failures in the original sessions. Remove the cumulative 1000-attempt cutoff from new batches. Existing finite batches retain their limits, listeners and journals.
- Stream sustained accounting history with bounded per-slot memory and serialize reservation numbers without delaying the immediate success gate behind disk writes. Retain durable counts, unresolved-restart protection and bounded recent dispatch diagnostics.
- Keep the fixed short upstream request, tool/title exclusion, requested output limit and per-workspace success gate. After a complete reply, new checks stop and in-flight requests finish naturally. Original B/b and automatic pause/Interrupt behavior remain unchanged.
- Add a native loopback acceptance path that preserves real retry defaults and requires an observed 5/5 reconnect, all fifty original-session continuations, more than 1000 real HTTP requests and sustained rejection before the fixture permits success. Protocol pressure and native CLI resource measurements remain separate evidence.

## 0.2.26

- Add explicit `probe.validation_mode=reachability` for anonymous AnyRouter route checks. A fixed malformed request never loads API credentials or requests model generation. Structured API authentication, capacity and rate-limit replies establish reachability; explicit network blocks and uncertain HTML remain distinct. Existing configurations retain complete-response validation unless this mode is selected.
- Keep route reachability separate from model availability and expose selectable, reachable, blocked, failed, recovering and untested counts with check times. Refuse stale state from another validation mode. Keep manual selection independent of the automatic pool.
- Match evidence freshness to the unchanged slow polling interval. Recheck a first transport failure, quarantine repeated failures, and require fresh recovery evidence after cooldown or configuration changes. Preserve existing model evidence, quarantine history and consumed probe reservations across the opt-in transition.
- Preserve N protocol fixes, original B/b behavior and automatic pause/Interrupt settings. Local private routing changes and anonymous route results are separate deployment evidence; API reachability does not guarantee model capacity or account billing behavior.

## 0.2.25

- Accept repeated upstream metadata headers, including separate Set-Cookie fields, on API and CONNECT responses. Keep native request headers and response framing/interpretation headers strict. Record fixed, bounded protocol diagnostics without credentials, cookies or upstream body text.
- Project each N slot's request outcome into the Supervisor table, focus details, workspace error count and an errors filter. Share the same decision with the continuation gate: confirmed congestion remains retryable within its original budget; uncertain requests are shown as blocked instead of working. Current failures supersede the old submitted footer message.
- Use a separate listener and owner directory for each immutable access runtime. Existing gateways, ports, native clients and journals remain in place when a new version starts. Original B/b, network modules, automatic pause and automatic Interrupt policy are unchanged.
- Extend local native acceptance with repeated response headers, 25 HTTP and 25 SSE congestion rejections, actual CCC continuation, and both initial/final panel projections. This does not establish AnyRouter availability or a particular account charge.

## 0.2.24

- Add a separate `N` / `--access-check` mode that retains 50 concurrent native slots while forwarding only a fixed, small Responses request. A complete assistant reply closes new admission inside the stream parser; in-flight requests finish naturally and automatic interruption remains OFF. Preserve original `B` and separate `b` until operator acceptance.
- Bound each opt-in job to 1000 durable HTTP reservations, with `max_output_tokens=128` on every upstream request. Drop native history, tool schemas, auxiliary title threads and tool continuations before the upstream. Do not remove rejected limits, refund cancelled attempts, or reopen an unresolved batch after restart. Output limits depend on upstream compliance and are not a billing guarantee.
- Share one asynchronous access gateway per configuration with four storage workers and independent job gates. Parse complete SSE events before chunk padding, reuse TLS contexts, close transport before slow cancellation persistence, and report failed initial cohorts as closed rather than spending more reservations on futile retries. Keep native checks separate from the existing network guard.
- Validate the optional mode with real native B50 in an existing workspace, exact UUID ownership and cleanup, plus separate 1000-request loopback TLS/CONNECT pressure. Protocol concurrency is not evidence that this Mac can host 1000 native CLI surfaces.
- Make original B authorize folder access for the exact inherited directory in that native invocation, including first-time home-directory launches. Keep the directory and original prompt, and do not change global Codex trust or approval settings. Native B50 acceptance starts from an untrusted directory and checks all 50 original-session continuations.
- Recognize Codex's pathless global AGENTS context when confirming the original B startup prompt. Explicit user events, malformed context and appended human text remain separate input and cannot grant continuation.
- Revalidate saved `different user prompt` startup blocks against the original session, transcript identity, submission offset and task. Persist bounded progress, keep the old rejection as evidence, and release only the confirmed slot's startup hold without replaying its prompt or changing operator pauses and exclusions.
- Cache batch reconciliation's validated configuration while its file identity is unchanged; check for changes at every authorization boundary. Skip fully confirmed completed jobs, bound idle worker caches, and read UI batch summaries only for visible workspaces while retaining all history.
- Share and index each native binding-file generation across historical B workers instead of repeatedly decoding the full archive. Detect replacement, deletion and malformed files on every use; keep fresh native identity and send checks. Share the existing fleet snapshot and preserve bytes/mtime of unchanged historical jobs after worker eviction.
- Expose the existing empty-directory short-answer policy as a separate `b` button/key, with explicit confirmation and the persisted mode shown in progress. Preserve uppercase `B`, unfinished batch policies and both automatic-pause/cut switches OFF. This opt-in startup avoids the first folder-trust dialog without trusting the user's home or changing global Codex configuration.
- Extend real native B50 acceptance to fail every initial turn on a private loopback API and require exactly one CCC continuation in each original session. Keep the default prompt, working directory, automatic pause OFF and network behavior unchanged.

## 0.2.23

- Bind each queued network probe to one credential and model snapshot. Pair completed results and reservations with that contract in the event journal. A temporarily unreadable credential file suspends probing and publication without erasing prior qualification or isolation; a real account/model change still requires new API admission.
- After three consecutive API failures of the same class across at least two candidate paths, delay deep recovery checks by 60, 120, 240 and at most 300 seconds. Light checks continue; completed success ends the delay. Keep durable reservations, completion spacing, restart barriers, route quarantine and manual selection independent.
- Prevent a previously qualified current path with repeated API errors from monopolizing deep checks. Other eligible paths may be checked while the current path waits its normal interval; API errors still do not trigger node quarantine or rotate the current selection.
- Add automatic-pool diagnostics to network status: ready/candidate counts, recent API outcomes, recovery delay, configured model, credential source and contract. Distinguish local credential/observer errors, upstream failures, rate limits, permission errors and route failures. Clash's ordinary delay-test Timeout is not a complete API validation result.

## 0.2.21

- Render only current cmux surfaces and use their current workspace names and references. Historical registrations no longer reappear as paused terminals or relabel a real workspace whose display number was reused.
- Copy the selected full native session ID with `y`/`Y` or by clicking its session cell. Unknown, conflicting and truncated IDs never replace the clipboard; clipboard work runs outside the input thread.
- Distinguish confirmed closed surfaces, inactive shells and queued followups from continuation faults. Require fresh matching workspace/process evidence, honor the native monitor's actual bounded observation cadence, and retain unconfirmed-delivery and live-owner failures.
- Treat failed janitor measurements as temporarily unavailable instead of inventing configuration drift. Block cleanup until a complete check succeeds, preserve genuine trips and operator pauses, and expose the original trip reason in the controller and Supervisor.
- Read janitor safety configuration consistently without a grep/tail/cut pipeline, replace baselines atomically, keep status read-only, and retain the cleanup gate when state publication fails. Recovery still requires the existing rearm/resume checks.
- Preserve existing B, continuation authorization and network behavior. Automatic workspace pause remains disabled; its optional rule still requires three consecutive complete real replies from one original session.

## 0.2.20

- Keep fleet target merging linear in targets and workspace rules, and move it outside shared target locks. Native completion monitoring and authorization no longer wait for a full fleet merge.
- Discover exact local Codex surface/workspace identities independently of slow GUI process snapshots. Expired, ambiguous, remote and noninteractive hints cannot enroll a target; native writer, original session, failed turn and input checks still gate every continuation.
- Pin canonical transcript paths for native monitoring instead of repeatedly resolving unchanged paths. Publish coverage per surface during a scan with a bounded measured freshness allowance, so a busy fleet does not repeatedly fall back to full viewport polling.
- Confirm missing B surfaces with a new topology request before declaring them closed. Reconcile falsely closed original slots only with matching launch receipts and current workspace membership; submitted work stays on its original confirmation path.
- Allow an explicit B after a definitively finished batch with closed/excluded slots. Keep live or uncertain old slots, pending submissions and creation receipts instead of duplicating the batch.
- Make both B confirmation paths report the current automatic-pause policy. Automatic pause remains off; the optional connectivity rule still requires three consecutive complete real responses from one original session.
- Add a fleet acceptance tool with 843 isolated surfaces, real native transcript parsing, durable send records and concurrent configuration changes, plus original-process loopback acceptance without production API requests.

## 0.2.19

- Separate the user-owned AnyRouter selector from the guard's automatic selector. Prepare complete static manual routes, ordered Tokyo dependencies and a preserved emergency default. An empty automatic provider or stopped detector cannot delete or override manual choices.
- Bind network waiting to the effective Clash route and selector configuration. GLOBAL/manual choices and other active profiles do not inherit an automatic-pool outage; a manual choice during a failed provider refresh remains visible.
- Keep the publisher and cleanup alive when health/status writes fail, including ENOSPC. Hold routing mutations while observer persistence is unavailable and never dispatch a paid probe without its durable reservation. Preserve consumed budgets and quarantine evidence.
- Persist unfinished probe reservations and wait a full configured budget interval after worker completion before the next paid request. Delayed fsync/journal work, queued workers, discarded evidence, clock changes and restarts cannot accelerate actual dispatch; runtime rate tightening takes effect on the same completion barrier.
- Identify the API credential by the actual key used by the probe, so JSON formatting and unrelated auth-file metadata cannot revoke every route's qualification. Real credential changes still require new admission.
- Extend same-binary AnyTLS acceptance to selector migration, manual rescue with a dead publisher and an Offline-only automatic pool, and cold startup without a publisher cache. Verify two old streams, newly produced frames, connection IDs, explicit stream ends and forced garbage collection.
- Preserve v0.2.18 B/continuation behavior and keep automatic workspace pause disabled. This update does not change B authorization, native events, scope, heartbeat or STOP logic.

## 0.2.18

- Keep automatic workspace pause disabled. B now launches the verified native Codex executable directly, without re-entering an old conditional launcher or adopting existing sessions.
- Replace first-delta success with three consecutive complete, nonempty successful turns from one exact native session. Exclude reasoning, tools, history and duplicate events; reset on failure or identity change. This optional policy remains off.
- Preserve session, transcript and submission evidence when a remote-endpoint error is displayed. Recovery may only relaunch a proved pre-session startup failure in its original surface.
- Restore four shared native initialization permits with bounded leases. A newly created tab does not immediately release its permit and flood the remaining cold starts.
- Recover high-demand failures despite a stale stalled-goal footer when the current original failed turn is proven. Deduplicate accepted submissions across restart and recheck native state after acquiring the workspace input lock.
- Recover the original failed turn when a missed Hook and an idle, closed rollout leave only the verified native thread writer lock. Check process birth, surface/workspace, file identities and lifecycle again before using that evidence.
- Keep observations running through unrelated batch configuration updates, preserve overdue readers' order, share one discovery snapshot and retain known targets when process enumeration is incomplete. Preserve the final input and pause checks.
- Show that automatic pause is disabled in the B confirmation and status display; historical first-event stops no longer claim connectivity under the new rule.
- Keep existing relay backends and all pause/history/configuration records during upgrade. No Clash or network-policy change is part of this repair.

## 0.2.17

- Add an optional independent AnyRouter network guard with isolated Mihomo probes, real Responses/SSE admission, persistent quarantine recovery and shared probe budgets. Keep a healthy commercial pool, rotate on confirmed route failure and reserve ordered Tokyo residential chains for fallback.
- Preserve consumed probe-budget reservations across wall-clock rollback, including guard restarts, instead of admitting an extra billable probe.
- Honor configured probe spacing longer than one minute across restarts while keeping the per-minute budget independent.
- Retain Clash's cached routes while a restarted publisher awaits its first selector reconciliation, instead of briefly publishing an offline-only catalog.
- Read subscription updates asynchronously so slow parsing cannot stall probe results, routing or heartbeats. Clear recovered subscription errors independently of probe-core faults and preserve a confirmed network outage in status.
- Date and order probe evidence by worker completion and refresh the reservation clock after local processing, preventing delayed results from becoming new admission evidence, clearing an intervening failure, or using an outdated probe-budget timestamp.
- Separate local probe setup failures from remote CONNECT/TLS failures. Fence both successful and failed in-flight evidence across detected physical interface changes, including DHCP self-assigned addresses, without erasing quarantine or refunding reservations. Preserve the current provider and selection while the interface is unavailable.
- Prefer validator-reachable recovery candidates without bypassing admission, and schedule overdue inventory fairly behind the current route. Use Interactive resource priority for the network service and retain bounded probe-stage, interface, reservation and selection diagnostics.
- Publish only admitted routes through a loopback provider, retain active definitions until selection commits, and pin complete-chain dependencies. Normal failover does not reload Clash or close connections. Add a same-binary stream-preservation acceptance tool for initial profile migration.
- Add isolated AnyTLS acceptance with two concurrent HTTPS streams, changed provider payloads, adapter pruning, forced garbage collection and explicit post-change frames/end markers; exercise the production binary without API traffic.
- Show network health in the Supervisor and expose `ccc network status`, `probe` and `install`. Only verified AnyRouter failed turns wait for a confirmed network outage; original B STOP, scope, heartbeat, pause and native-turn gates remain independent.
- Resolve native named profile files and attached CLI options when binding failed turns to AnyRouter. Exclude remote clients, legacy profile ambiguity, prompt text after `--`, and configuration changes or replacements during inspection so other providers cannot inherit an unrelated network pause.
- Require local process ownership for native error-URL binding as well. Distinguish the actual Responses request endpoint from help links in an upstream error body.

## 0.2.16

- Fence new B workspace input synchronously when a native model event arrives, before awaiting membership verification. Only confirmed current membership authorizes success and interruption; moved surfaces release the provisional fence without stopping the old workspace.
- Require structurally valid, contiguous B job slots for both original and migrated protection rules. Reject malformed records instead of treating their presence as authorization.
- Preserve every original session on any migration failure before history preflight completes, including discovery and fence-persistence errors. Keep post-preflight setup failures on the existing scoped stop path.
- Require verified stopping within one second before B can rearm a successful pool. Late or incomplete proof keeps the pool paused until an explicit W recovery.
- Keep stalled goals on the verified native goal-resume path. Missing or already-consumed goal evidence cannot fall through to an ordinary continuation prompt.

## 0.2.15

- Interrupt every Codex in a genuine B batch workspace on its first fresh native model response. Fence new/queued requests immediately, verify native backend exit, and escalate exact processes at 350/650 ms against a one-second deadline. Current workspace UUIDs and microsecond process identities exclude other workspaces and moved surfaces.
- Add a private native RPC relay, independent watchdog, persistent stop records and original-session migration. Early success cancels unfinished batch slots. W restores the same sessions without replaying prompts or filling cancelled slots; B after confirmed success starts a new batch. Persist empty sessions without model calls and suppress hidden title-generation requests during connection tests.
- Reconcile exited fork processes before reporting a coverage failure. Finish original-history preflight before migration can stop a process; refuse destructive migration when the original writer owns an unlinked or replaced history file.
- Treat the global Dock as window-owned even when cmux displays it under the selected workspace, so B never interrupts unrelated global Dock sessions.
- Recover a verified native stalled goal even when its original rollout was unlinked or replaced. Require the live writer, original SQLite identities, matching terminal error and current blocked goal; issue one native `/goal resume` with separately verified draft and Enter. Ordinary slash-command sending remains disabled.
- Add local-upstream acceptance for real cmux B50, early cancellation, W/B lifecycle, native/watchdog failure, moved-surface isolation and unlinked-rollout goal recovery.

## 0.2.14

- Recognize the dim background-terminal status bar when verified RGB composer particles occupy its usual blank separator. Keep the same position, complete text, dim-style and wrapping checks; real output and unverified particles still block recovery. This fixes completed rate-limit/high-demand turns incorrectly marked as superseded on animated Codex surfaces.

## 0.2.13

- Keep active native Codex reconnects out of the send queue before topology preflight, so a provider outage cannot fill every send slot with tasks that are still retrying. Revalidate completion again before actual input.
- Match both `We're` and `We’re` in the complete high-demand banner, including wrapped text. A typographic apostrophe must not leave an authorized failed task classified as idle.
- Recognize native Hook termination cards without an exit status, as well as timeouts, when a current provider failure needs continuation. Hook failures alone never trigger input; explicit hook decisions and newer task output still block it.
- Add a backed-up, opt-in migration for the legacy Codex shell/launchd binary-copy loop, and document matched official CLI/helper upgrades without resetting sessions or TCC permissions.
- Confirm the original batch task through combined AGENTS/environment context and incremental, partial JSONL records. Persist proof before releasing startup protection; recover legacy holds from every relevant batch.
- Separate startup holds from operator exclusions and show `整池／启动中`. Repeated workspace authorization is idempotent and preserves manual P, exclusions and per-surface pauses.
- Share timestamped tree/process inventories across the watcher, panel and batch workers. Coalesce failed scans, limit global process discovery to once per five seconds, and continue local confirmation during RPC failures.
- Share four startup permits and at most two starts per second. Menus and drafts yield their permit; uncertain RPCs keep their durable record without monopolizing capacity. A waiting pool cannot block all other pools, and capacity checks read only active jobs.
- Give new batches separate SQLite runtimes, seeded through read-only native metadata backups. Avoid both the busy global log database and a full reindex of old rollouts. Discover new Codex children directly from the bootstrap shell when system.top is unavailable.
- Confirm the first task without waiting for topology refresh, releasing its startup permit promptly. Read native writer descriptors directly on macOS instead of launching lsof for each poll; incomplete reads, descriptor reuse and process/session changes still reject evidence.
- Let send preflights join an in-flight cross-process topology refresh with a bounded wait, retaining fresh-snapshot requirements instead of repeatedly caching a transient `tree refresh pending` failure.
- Read and rank janitor candidate timestamps in one process, retaining oldest-first selection and all disposal checks without spawning a separate `stat` for every candidate.
- Queue B when macOS PTYs are exhausted instead of creating unusable tabs. Recover proven pre-session database/PTY startup failures in the same surface, preserving native sessions, drafts and operator pauses. Include an optional LaunchDaemon for macOS's supported 999-PTY ceiling.
- Retry cmux's exact pre-dispatch polling rejection with exponential backoff, including legacy batch slots stranded with stale launch receipts. Preserve uncertain deliveries and recheck original surfaces, native sessions, drafts and pool authorization before each retry.

## 0.2.12

- Confirm a new native Codex session before its first rollout exists, using the
  original process and UUIDv7 writer lock. Ignore read-only history index files
  when recovering the active transcript.
- Submit each batch prompt with a separately recorded Enter after verifying
  its exact draft. Handle terminal spans that merge prompt padding and text;
  preserve extra user text and ambiguous delivery instead of resubmitting.
- Confirm first-task starts from both native user-message formats. Retain the
  original launch time when retrying a paused batch.
- Recognize the complete rate-limit banner when native Codex adds a second
  prefix, while retaining draft, menu and quoted-example protection.

## 0.2.8

- Wake guarded observation from original native failures; retry a temporarily
  unavailable observation every second without rereading unchanged transcripts.
  Drafts, menus, queues and acknowledged input stop priority retries.
- Use the advertised control socket for inventory and Codex continuation,
  require process-inclusive inventory, and preserve uncertain delivery records.
  Handle animated composer overlays, word-wrapped errors, native HTTP failures,
  and stale Working text above a later failure.
- Add `P` for workspace pause/Interrupt and `W` for workspace resume. Persist
  the pool pause before input, drain in-flight Codex input with a workspace
  barrier, then send Escape to live main-area Codex. Keep original sessions,
  individual pauses/exclusions, and the pool gate on partial transport failure.
- Retry transient cmux read/socket failures without permanently pausing authorized
  surfaces. Preserve explicit pauses and delivery records.
- Scan the full visible viewport when terminal grids contain bottom padding.
  Recognize the exact two-line Codex Hook timeout diagnostic without treating it
  as new task progress; other Hook errors and user/approval text stay protected.
- Wait for the original Codex task to end before continuation, and revalidate
  that task at the input boundary. Persist one submission per failed task.
  Recover missing Hook identity from the live process's original open transcript,
  checking PID/start time and both cmux UUIDs without fabricating Hook events.
- Keep the native-task guard active while shared process identity is refreshing;
  a missing Hook plus a pending process snapshot is not a legacy-client bypass.
- Reconcile timed-out input using two fresh empty-composer observations and an
  unchanged failed task. Verified absent input can retry instead of remaining
  blocked forever. Queued CCC prompts retain a durable, single-attempt recovery
  record; user drafts and ambiguous delivery remain protected.
- Remove the unwanted delayed-observation label from the Supervisor.
- Expire janitor quarantine after three hours, run expiry independently, and
  drain approved backlogs in bounded batches with restartable progress records.

## 0.2.7

Includes the previously unpublished 0.2.2–0.2.6 working drafts.

- Replace whole-batch polling with independent per-UUID deadlines, bounded
  observation/send pools (32/8 by default), and completion wakeups. Slow readers
  and sends no longer hold every target until a batch finishes. Share process
  snapshots and their classification, and bound background maintenance work.
- Read fresh viewports over the CLI-discovered cmux v2 socket without spawning
  a process for every read/replay. Validate request and target identities, bound
  response size and total timeout, and retain CLI fallback for legacy/auth modes.
- Reuse one current grid for known error candidates while retaining lightweight
  text checks for idle/Working/menu states. Share a single fleet process scan,
  finish diagnostic refreshes before declaring Hook inventory complete, and
  remove launchd Background throttling from the deadline-sensitive watcher.
- Keep missing/unverified Claude Hooks and known Hook/model blockers out of the
  healthy continuation count even when the terminal viewport is readable.
- Preserve workspace-scoped discovery over the shared fleet snapshot and bound
  watcher thread switching to reduce deadline-thread GIL starvation.
- Spread revisit deadlines across the configured period, retaining immediate
  first reads and avoiding cadence drift or bursts after missed deadlines.
- Remove unchanged-config lock convoys and whole-fleet copies/owner inspections
  from shared locks. Wake at observation deadlines, persist the already encoded
  state once, and prevent Claude event-error persistence from deadlocking.
- Coalesce concurrent durable state writes and publish health outside the
  scheduler. Persist every send attempt before input; recheck authorization
  after persistence. Ignore stale workers after pause or registration changes.
- Re-read each send candidate and retain Working, composer, queue, Dock,
  manager, completion and Claude Hook guards. A send timeout remains
  `delivery_unknown` across restart until read-only progress evidence resolves
  it. A lone prompt echo below an old error is insufficient confirmation.
- Report actual read age, dispatch lag, send queue/persistence/transport times
  and delivery outcomes in status and Supervisor. Stack health requires this
  evidence, and status reads no longer run live process/discovery scans.
- Recover current high-demand and rate-limit banners across wraps, reconnect
  details and background-terminal chrome on the configured repeat interval.
  Keep the 60-second floor for reconnect-only stalls. Recognize the renamed
  tool-call queue banner and retain current errors beneath continuation echoes.
- Follow live Codex tabs in explicitly monitored, unpaused panes while honoring
  current registration and workspace exclusions at the input boundary.
- Show a current `400 invalid_encrypted_content` as a provider blocker without
  sending retry prompts or replacing the session.

## 0.2.1

- Recognize current Codex reconnect errors across split spans, wrapped status
  lines and nested `high demand` details while retaining genuine Working guards.
- Enforce a 60-second reconnect repeat floor across timer/request changes and
  watcher restarts. Ordinary error retries keep their configured interval.
- Recognize both queue headers across wraps and a lone pending continuation;
  accepted prompt echoes supersede older errors until a new error appears.
- Ignore verified RGB braille overlays with dim composer placeholders, while
  protecting typed placeholder text and actual braille input.
- Report provider quota-specific 401 errors as `token_exhausted` / `额度耗尽`
  without sending or changing credentials, sessions or monitoring settings.

## 0.2.0

- Revalidate the latest genuine Stop rejected before explicit Claude enrollment,
  preserving its ID, ordering, rejection provenance and submit deduplication.
- Report component-owned terminal observation coverage and registration readiness;
  active gaps and unknown evidence no longer hide behind a healthy daemon PID.
- Recover current text reads through validated viewport replay; distinguish
  uninitialized native runtimes and reject foreign processes attached by TTY reuse.
- Install checksummed immutable watcher bundles outside Documents and retain
  rollback without restoring configuration, state or event ledgers.
- Wait through launchd's asynchronous removal interval with bounded bootstrap
  retries, including the rollback path.
- Retain deferred Stop ordering, later-prompt supersession and HTTP retry guards.
- Recover Codex provider `rate limit exceeded` banners without requiring a 429
  prefix, including wrapped text, while preserving working/input/queue guards.
- Bring the current TUI, stack, janitor, profile manager, diagnostics and regression
  suites into the existing public repository with Python 3.10+ compatibility.
- Add isolated profile PTY tests, macOS CI, release manifests and operations notes.

## 0.1.0

Initial public source release.
