<div align="center">

<img src="assets/logo.svg" alt="CCC" width="80">

# CCC

**When Codex or Claude Code stalls, CCC can continue the work in the same terminal session and keep the draft next door intact.**

[![CI](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml)
[![release v0.3.14](https://img.shields.io/badge/release-v0.3.14-255979)](https://github.com/lzhs1995/ccc/releases/tag/v0.3.14)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![macOS 13+](https://img.shields.io/badge/macOS-13%2B-555)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-356484)
[![Agent guide for Codex · Claude · Gemini · Grok](https://img.shields.io/badge/agent_guide-Codex_%C2%B7_Claude_%C2%B7_Gemini_%C2%B7_Grok-555)](docs/agent-guide.md)

[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[See an example](#example) · [Get started](#start) · [Support & limits](#boundaries) · [Check my setup](#check) · [Features](#features) · [Architecture](#architecture) · [Related projects](#related-projects) · [Changelog](#changelog) · [Citation](#citation) · [Star History](#star-history)

![CCC Workflow Illustration](assets/hero-demo.svg)

<sub>Synthetic offline workflow illustration. The console labels and local backoff are illustrative. In the live TUI, a 429 with no recorded server deadline shows “provider deadline unknown”.</sub>

</div>

<a id="demo"></a>

<details>
<summary>Watch the earlier offline demos</summary>

Five injected scenarios exercise the watcher in a pinned version. Silent videos have English and Traditional Chinese captions. The recordings use fixtures throughout. [Overview (0:34)](https://youtu.be/_T-k7GqMz0M) · [Walkthrough (3:20)](https://youtu.be/PD9xPhSQZvQ)

</details>

<a id="example"></a>

## Ten seconds with a stopped session

Two Codex panes share a workspace. A hits a rate limit while you are typing in B. The following is an illustrative transcript with placeholder IDs.

```text
Before CCC
  /Users/demo/research  ·  Codex  ·  SID <DEMO-A>
  ❯ Run the chapter checks.
  ■ 429 Too Many Requests
  ❯ Which pane stopped? Did my last retry get through?

With CCC on the authorized pane
  A  <DEMO-A>  ❯ Run the chapter checks.
  B  <DEMO-B>  ❯ Add a note about the sample size…
  A  429 → wait for the next eligible attempt → continue A once
  A  <DEMO-A>  native transcript records the next turn → chapter check produces output
  B  <DEMO-B>  original draft still in the editor
```

<a id="features"></a>

## Features

![Four offline continuation tests on synthetic fixtures](assets/features-overview.png)

<sub>Frames from the published walkthrough (commit a369955). The four tests are unchanged on main (979ad79), where they pass. A fake client stands in for the terminal and no model runs.</sub>

1. **One continuation per recoverable failure.** After a 429, an SSE idle timeout or another retryable error, CCC sends one bounded continuation into the original Codex or Claude Code session and reads that session for the receipt. Panel 1: the acknowledgement times out, the agent starts working, and the attempt is confirmed without a second send.
2. **An uncertain send is never repeated.** An attempt with unknown delivery stays in its ledger across restarts. Panel 2: an echo of an older error sends nothing.
3. **Drafts and working agents are left alone.** CCC checks the turn and the composer just before input. Panel 3: while the agent works or a draft sits in the composer, nothing is sent.
4. **A pause wins.** A durable reservation precedes each input, and a pause set during that write cancels the send. Panel 4: zero input, cancelled.
5. **Herdr panes, offline restore and optional services.** A separate guard covers agent panes inside Herdr, the restore tool plans from a saved v3 snapshot, and the network guard and batch checks stay off until configured.

<a id="start-by-inspecting"></a>
<a id="for-coding-agents"></a>

<a id="start"></a>

## Start with the workflow you use

**Ask your agent to install the skill**

> Install the CCC operator skill from https://github.com/lzhs1995/ccc for this client. Use its read-only check to show me which sessions it can see.

Clients with Agent Skills support can install the root skill. Other agents can read it directly. Service installation and permission to send input are separate steps. [SKILL.md](SKILL.md) · [AGENTS.md](AGENTS.md) · [Operator guide](docs/agent-guide.md)

**A 30-second read-only check**

Use macOS 13+, Python 3.10+ and cmux. Install Codex or Claude Code separately. The optional access checker needs Python 3.11+, and the multi-Herdr guard uses Python 3.14. [cmux](https://cmuxterm.app/)

```sh
git clone https://github.com/lzhs1995/ccc.git
cd ccc
python3 -B cmux_codex_watch.py status
python3 -B bin/cmux-stack status --json
```

In an existing checkout, start with the two Python commands. Look for the watcher's mode, timestamp and unavailable components. A missing connection calls for inspection.

<a id="install-and-opt-in"></a>

**Set up your terminal in three steps**

| Where the work lives | 1. Find the target | 2. Check the match | 3. Choose the action |
| --- | --- | --- | --- |
| cmux | Install the watcher and open `ccc tui`. | Select the intended Codex surface and press `a` to enroll that surface. | Review all enrollments with `ccc status` before enabling global sending with `ccc arm`. |
| cmux + Herdr | Install the separate observation instance. | Run `verify`, then `once` and inspect the inner pane and native session ID (SID). | After authorizing the intended workspace, follow the armed setup in the Herdr guide. |
| Offline restore | Choose the v3 snapshot containing the saved panes. | Stage it in a fresh directory. Read `plan.json` and check held seats. | Rehearse in an isolated Herdr session and confirm the original history in each eligible CLI. |

<details>
<summary>Commands, identifiers and installation effects</summary>

**cmux.** Installation writes local files, loads or replaces the CCC LaunchAgent and expects writable aliases under `/opt/homebrew/bin`. Fresh installations start in dry-run with Claude continuation disabled. Existing installations retain their configuration.

```sh
python3 cmux_codex_watch.py install
ccc tui
```

For CLI enrollment, replace `FULL_SURFACE_UUID` with the verified full UUID. `arm` clears the global pause and affects all enrolled targets. Use `ccc dry-run` to return to observation.

```sh
ccc track-surface FULL_SURFACE_UUID
ccc status
ccc arm
```

Claude also requires `--allow-non-codex`, `claude_enabled: true` and valid native Hook evidence. The outer Herdr surface alone cannot identify an inner pane. [Registration](docs/registration-observation.md) · [Codex Hooks](docs/codex-hooks.md) · [Operations](docs/operations.md)

**Herdr.** From the checkout, install an observation instance in a new directory and run one cycle. This creates instance files. The native reader targets Herdr 0.9.5, protocol 22.

```sh
instance="$HOME/.ccc-herdr-observe"
python3.14 -B integrations/herdr/manage.py install --instance "$instance"
python3.14 -B integrations/herdr/manage.py verify --instance "$instance"
python3.14 -B integrations/herdr/manage.py once --instance "$instance"
```

The guide identifies the direct watcher's control file for `--arm`, and explains how to stop `serve` before rolling back the instance. Existing guard state belongs to its original controller. [Herdr setup and rollback](docs/herdr.md)

**Offline restore.** Set `SNAPSHOT` to the file path and `SESSION` to the saved name. Choose an unused output directory.

```sh
python3 -B integrations/herdr-restore/restore.py stage --snapshot "$SNAPSHOT" --session "$SESSION" --out ./preview
python3 -m json.tool ./preview/plan.json
```

`stage` writes the layout and plan. The guide covers `--auto-enter`, the separate server and client, and original-history evidence for Codex, Claude, AGY and Grok. [Offline restore guide](integrations/herdr-restore/README.md)

</details>

## Five checks before CCC continues a turn

1. **Authorization.** Check the mode, pauses, exclusions and scope of the existing controller.
2. **Identity.** Match the surface or inner pane, foreground process and selected native session. Claude also needs its Hook evidence.
3. **Current turn.** Check that the failure is recoverable and current. A later turn, an active reconnect or a completed Goal changes the decision.
4. **Composer.** Preserve drafts and unanswered questions. A clear input line is one of several requirements for submitting.
5. **Attempt and receipt.** Respect the applicable budget and backoff. Keep an unresolved attempt in its ledger and read the original session before deciding what to do next.

<a id="what-is-available"></a>

<a id="boundaries"></a>

## What CCC can recover

| CCC handles | Where its responsibility ends |
| --- | --- |
| Guarded continuation for enrolled Codex and Claude Code sessions, including supported Herdr panes. | Gemini and Grok can follow the operator guide. Their own live turns have no automatic continuation adapter here. |
| Retryable transport failures, including `idle timeout waiting for SSE` and `Encrypted function output content could not be decrypted or decoded.` | A provider can keep returning 429 or 503. When its deadline is unavailable, the service's exact reset time is unknown. |
| Separate evidence for detection, delivery, native receipt and subsequent work. | A delivery record alone cannot confirm receipt or completion. |
| An offline reconstruction plan from the chosen snapshot and verifiable native histories. | Missing identities leave the affected seats held. Full reboot recovery depends on the saved state and each client. |

## How the two terminal layers fit together

```mermaid
flowchart TD
    W["cmux workspace"] --> S["cmux surface"]
    W --> H["Herdr"]
    H --> P["Inner agent pane"]
    S --> G["Direct watcher"]
    P --> I["Herdr guard"]
    G --> C["Scope, identity, turn and draft checks"]
    I --> C
    C --> A["Authorized attempt"]
    A --> R["Read original session for receipt"]
```

```text
Observe & operate
  cmux_codex_watch.py        cmux_supervisor_tui.py
Nested terminals & offline recovery
  integrations/herdr/        integrations/herdr-restore/
Provider limits & networking
  ccc_provider_retry.py      ccc_access_budget.py      ccc_network_guard.py
Operator guides & checks
  SKILL.md                   docs/                     tests/          scripts/
```

In `ccc tui`, lowercase `a` scopes enrollment to one surface and `w` enrolls its workspace. Lowercase `b` opens 50 empty-directory slots. Uppercase `N` opens 50 slots for short requests. Each request asks for up to 128 output tokens. New batches have no cap on total HTTP requests or runtime and stop scheduling new checks after one complete reply. Usable concurrency depends on the provider and network. [Columns and shortcuts](docs/legacy-reference.md) · [Network guard](docs/network-guard.md)

<a id="architecture"></a>

## Architecture

![CCC architecture: commands, the watcher, optional services, the Herdr guard and offline restore, and the programs outside the repository](assets/architecture.png)

<sub>Each numbered box is a script in this repository at main 979ad79; the boxes on the right are separate programs. Solid arrows run or send, dashed arrows read.</sub>

**Commands and status (1–2).** `ccc` subcommands and `ccc tui` change the configuration, and the TUI does so only through the core CLI. `bin/cmux-stack status` gives one read-only view of the watcher, the cmux janitor and the `ccp_new.py` profiles.

**Watcher (3–7).** launchd runs one LaunchAgent, `cmux_codex_watch.py watch`. It reads each surface's screen, process and composer on a bounded schedule, applies the five checks and makes at most one attempt: one paste and one Enter through cmux. The receipt comes from the agent's native session. Claude Code reports its events through a non-blocking hook.

**Optional services (8–9).** The network guard probes and switches one configured Mihomo selector and writes a `status.json` that the watcher and the TUI read. The TUI's `b` and `N` batches use 50 Codex tabs in one pinned workspace, and each check is reserved before it reaches the provider. Both stay off until configured.

**Herdr guard and offline restore (10–11).** For agent panes inside Herdr, the guard re-checks the server, pane, process and native turn just before one API submission. The restore tool stages a plan from one v3 snapshot and resumes only ready seats.

**Outside the repository.** launchd, cmux, Codex, Claude Code, Mihomo, the model provider and Herdr are installed and run separately.

<a id="development-and-publication"></a>

<a id="check"></a>

## Check your setup in five commands

Run from the repository root. The revision, available arguments, watcher state, enrolled targets and component status give you five points to compare when diagnosing a missed continuation.

```sh
git rev-parse --short HEAD
python3 -B cmux_codex_watch.py --help
python3 -B cmux_codex_watch.py status
python3 -B cmux_codex_watch.py list
python3 -B bin/cmux-stack status --json
```

<a id="related-projects"></a>

## Related projects

![Related projects: the same author's bundled code, and Herdr, cmux and Mihomo as separately installed dependencies](assets/related-projects.png)

Figure 3 shows [CCC 0.3.5](https://github.com/lzhs1995/ccc/commit/979ad79585216a8cbcb9a1f24cf44034fb27da79) on 2026-12-09. The bundled scripts are based on [multi-agent-collaboration 0.4.58](https://github.com/lzhs1995/multi-agent-collaboration/commit/366ac76b6f23b16d3e00900db2c2ea33c1752cf4).

**Mihomo in Figure 3.** CCC calls the Go proxy core’s [controller API on Alpha at 8800161](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/hub/route/proxies.go). The LICENSE files in that snapshot and [release v1.19.34](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.34) both contain the GNU GPL v3 text. GitHub’s MIT label refers to the default branch [main at 008b91b](https://github.com/MetaCubeX/mihomo/blob/008b91bfe8c0e2daca0ab69061efd9ea1ad71bd2/README.md), which describes a Python data model.

CCC is not a GitHub fork and contains no Herdr, cmux or Mihomo code. It calls their command-line or socket interfaces, and you install them separately. Codex and Claude Code are separate products.

| Project | Relation | What CCC uses | How they differ | License | Checked |
| --- | --- | --- | --- | --- | --- |
| [herdrdev/herdr](https://github.com/herdrdev/herdr) | Runtime dependency of the Herdr guard; no code copied | Socket methods `session.snapshot`, `pane.read`, `pane.process_info`, `pane.send_input` and `agent.prompt` | Herdr is the terminal multiplexer. CCC decides whether one continuation is safe to submit to a pane. | Apache-2.0 | 2026-12-09 |
| [manaflow-ai/cmux](https://github.com/manaflow-ai/cmux) | Runtime dependency; no code copied | CLI commands `read-screen`, `send` and `send-key` | cmux is the terminal app. CCC watches its surfaces and sends at most one bounded input. | App and CLI GPL-3.0-or-later; some server directories BUSL-1.1 | 2026-12-09 |
| [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) | Optional dependency of the network guard; no code copied | Controller call `PUT /proxies/<group>` on one configured selector | Mihomo is the proxy core. CCC only probes and switches the selector you name. | GNU GPL v3 ([Alpha](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/LICENSE) · [v1.19.34](https://github.com/MetaCubeX/mihomo/blob/0455d0d28c4526937380505153e65a843d8612e8/LICENSE)) | 2026-12-09 |

Code by the same author is bundled in two places, listed in [NOTICE](NOTICE):

- `integrations/herdr/runtime/mac/source/` is a copy of [multi-agent-collaboration](https://github.com/lzhs1995/multi-agent-collaboration) 0.4.58 (MIT). 102 of its 106 files are unchanged, 3 are edited and 1 is new.
- `integrations/herdr/guard/ccc_original_writer_check.py` is identical to `scripts/resume_check.py` in [runtime-recovery-kit](https://github.com/lzhs1995/runtime-recovery-kit), which has no license file.

[cross-device-remote](https://github.com/lzhs1995/cross-device-remote) and [agent-ops-skills-public](https://github.com/lzhs1995/agent-ops-skills-public), also by the same author, share no code with CCC.

## Changelog

Selected changes. Release dates for v0.3.13 and v0.3.14 use Taipei time (UTC+8).

| Version | Changes | Release Date |
| --- | --- | --- |
| [0.3.14](https://github.com/lzhs1995/ccc/releases/tag/v0.3.14) | In Herdr and cmux, CCC can resume a Codex turn when the local gateway reports an upstream request failure with HTTP `409`. It also honors `Retry-After` on `429` responses. | 2026-12-17 |
| [0.3.13](https://github.com/lzhs1995/ccc/releases/tag/v0.3.13) | After an in-place Antigravity CLI update, CCC can recognize an existing session and continue its work in Herdr or cmux. | 2026-12-16 |
| [0.3.6](https://github.com/lzhs1995/ccc/releases/tag/v0.3.6) | Native Codex `429 Retry-After` SQLite floor, cross-tab Codex validation, cycle stage timings, pooled Claude 401/403 friction reset, `goal_status`/`continued-in` Stop completion guards and HFS+ B50 cache fix. | 2026-12-13 |
| 0.3.5 (merged) | Resume error-free stalled Codex 0.164+ Goals with bounded backoff; non-retryable Anthropic Safeguards / disabled-key guards; Claude 2.1.303 post-compact & system-queued turn handling (shipped in `v0.3.6`). | 2026-12-09 |
| [0.3.4](https://github.com/lzhs1995/ccc/releases/tag/v0.3.4) | Multi-primary Codex CLI hold classification, compaction catch-up capping and Claude Safeguards circuit breaker. | 2026-12-01 |
| [0.3.3](https://github.com/lzhs1995/ccc/releases/tag/v0.3.3) | Claude 2.1.303+ `prompt_snapshot` bookkeeping and post-receipt compaction progress auditing. | 2026-12-01 |
| [0.3.2](https://github.com/lzhs1995/ccc/releases/tag/v0.3.2) | Zero-held Claude 2.1.303+ native evidence reader and viewport hardening. | 2026-12-01 |
| [0.3.1](https://github.com/lzhs1995/ccc/releases/tag/v0.3.1) | Orphaned pre-I/O intent retirement, superseded-turn recovery and forward-offset native receipt verification. | 2026-12-01 |
| [0.3.0](https://github.com/lzhs1995/ccc/releases/tag/v0.3.0) | Redesigned three-language showcase, operator skill, TUI feedback and multi-Herdr suite. | 2026-12-01 |
| [0.2.29](https://github.com/lzhs1995/ccc/releases/tag/v0.2.29) | Automatic manual-route failover when an explicitly selected AnyRouter route becomes unreachable or returns HTTP 403. | 2026-09-28 |
| [0.2.28](https://github.com/lzhs1995/ccc/releases/tag/v0.2.28) | First-wave connection retry and one-shot recovery for stalled 50-session N batches. | 2026-09-27 |
| [0.2.27](https://github.com/lzhs1995/ccc/releases/tag/v0.2.27) | Sustained 50-session N retry mode without cumulative attempt or elapsed-time cutoffs. | 2026-09-27 |

Full history: [CHANGELOG.md](CHANGELOG.md) and [Releases](https://github.com/lzhs1995/ccc/releases).

## Citation

If CCC contributes to published work, please cite it:

```text
Lu, R. (2026). CCC (Claude & Codex Continuation Guard) (Version 0.3.14) [Computer software]. https://github.com/lzhs1995/ccc
```

```bibtex
@software{Lu_CCC_Claude_2026,
author = {Lu, Ruipeng},
license = {MIT},
month = dec,
title = {{CCC (Claude \& Codex Continuation Guard)}},
url = {https://github.com/lzhs1995/ccc},
version = {0.3.14},
year = {2026}
}
```

GitHub's "Cite this repository" button in the sidebar produces the same APA and BibTeX entries from [CITATION.cff](CITATION.cff).

## Star History

[![Star History Chart](https://api.star-history.com/svg?repos=lzhs1995/ccc&type=Date)](https://star-history.com/#lzhs1995/ccc&Date)

Use sanitized examples when reporting a problem. [Changelog](CHANGELOG.md) · [Published releases](https://github.com/lzhs1995/ccc/releases) · [Contributing and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Project artwork](docs/branding.md) · [MIT](LICENSE)
