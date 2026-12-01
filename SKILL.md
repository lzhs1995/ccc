---
name: ccc
description: Inspect CCC continuation for Codex and Claude Code in macOS cmux and nested Herdr panes. Use when checking a stalled session, reporting recovery evidence, or installing or withdrawing a requested guard.
---

# Operate CCC

Start in the CCC checkout that contains `cmux_codex_watch.py`. If only this skill file was installed, locate the user's checkout first. A skill installation gives the agent operating instructions. Enabling a guard is a separate action.

## Inspect

Run the following commands from the checkout. Capture the revision, status timestamp, watcher mode and enrolled targets.

```sh
git rev-parse --short HEAD
python3 -B cmux_codex_watch.py status
python3 -B cmux_codex_watch.py list
python3 -B bin/cmux-stack status --json
```

If a component is unavailable or its last observation is stale, report that condition. For direct cmux, match the full workspace and surface UUIDs to the native session. For Herdr, also match the inner pane and original SID. Codex and Claude Code are the guarded input targets. Gemini and Grok can use this guide as operators.

## Install the requested component

- **Direct cmux.** With permission to install the watcher, run `python3 -B cmux_codex_watch.py install`. This writes local files and loads or replaces the LaunchAgent. A fresh installation starts in dry-run. An upgrade carries forward its configuration. Inspect it before changing enrollment or enabling sending.
- **Nested Herdr.** With Python 3.14, follow the observation-only install, verify and one-cycle commands for the chosen instance. Use the existing controller for an armed instance. [Herdr operator guide](docs/herdr.md)
- **Offline recovery.** Use the saved topology and native session bindings to review the restoration plan. [Recovery procedure](integrations/herdr-restore/README.md)

## Verify the original session

Read its failure, draft state, current turn, authorization, provider wait and original delivery attempt. For unknown delivery, inspect that attempt's native receipt before considering another send. Report whether the original SID received a continuation and whether its next turn produced work or another failure. Record a public-safe target alias and timestamps. [Agent guide](docs/agent-guide.md)

## Withdraw

For a single direct surface, use `ccc untrack-surface FULL_SURFACE_UUID` and check `ccc list` plus `ccc effective` for broader policies. To suspend sending globally when requested, use `ccc dry-run` and confirm the mode with `ccc status`. For a Herdr instance, end its own foreground `serve` normally and run `python3.14 -B integrations/herdr/manage.py rollback --instance "$instance"` with the same instance path used at install. Keep the attempt ledger, budgets and session history. [Registration](docs/registration-observation.md) · [Herdr rollback](docs/herdr.md)
