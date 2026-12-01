<div align="center">

<img src="assets/logo.svg" alt="CCC" width="80">

# CCC

**When Codex or Claude Code stalls, CCC can continue the work in the same terminal session and keep the draft next door intact.**

[![CI](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml)
[![Release v0.3.4](https://img.shields.io/badge/release-v0.3.4-255979)](https://github.com/lzhs1995/ccc/releases/tag/v0.3.4)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![macOS 13+](https://img.shields.io/badge/macOS-13%2B-555)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-356484)
[![Agent guide for Codex · Claude · Gemini · Grok](https://img.shields.io/badge/agent_guide-Codex_%C2%B7_Claude_%C2%B7_Gemini_%C2%B7_Grok-555)](docs/agent-guide.md)

[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[See an example](#example) · [Get started](#start) · [Support & limits](#boundaries) · [Check my setup](#check)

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

Use sanitized examples when reporting a problem. [Changelog](CHANGELOG.md) · [Published releases](https://github.com/lzhs1995/ccc/releases) · [Contributing and tests](CONTRIBUTING.md) · [Security](SECURITY.md) · [Project artwork](docs/branding.md) · [MIT](LICENSE)
