<div align="center">

<img src="assets/logo.svg" alt="CCC" width="80">

# CCC

**Codex 或 Claude Code 中断时，CCC 可以在原终端会话接着做，也保住隔壁面板里打到一半的草稿。**

[![CI](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml)
[![release v0.3.18](https://img.shields.io/badge/release-v0.3.18-255979)](https://github.com/lzhs1995/ccc/releases/tag/v0.3.18)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![macOS 13+](https://img.shields.io/badge/macOS-13%2B-555)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-356484)
[![Agent guide for Codex · Claude · Gemini · Grok](https://img.shields.io/badge/agent_guide-Codex_%C2%B7_Claude_%C2%B7_Gemini_%C2%B7_Grok-555)](docs/agent-guide.md)

[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[看效果](#example) · [开始使用](#start) · [能力边界](#boundaries) · [检查我的环境](#check) · [功能](#features) · [架构](#architecture) · [相关项目](#related-projects) · [更新日志](#更新日志) · [引用](#引用) · [Star 历史](#star-历史)

![CCC Workflow Illustration](assets/hero-demo.svg)

<sub>合成离线流程示意图。图中的控制台标签与本地退避用于说明流程。实际 TUI 遇到 429 且没有服务端期限记录时，会显示“provider deadline unknown”。</sub>

</div>

<details>
<summary>观看早期版本的离线演示</summary>

视频用五组合成夹具，在固定版本的守卫中注入故障，配有繁体中文和英文字幕，无声。 [概览 (0:34)](https://youtu.be/_T-k7GqMz0M) · [完整演示 (3:20)](https://youtu.be/PD9xPhSQZvQ)

</details>

<a id="example"></a>

## 10 秒看懂一次续跑

同一工作区里开着两个 Codex 面板。A 遇到限流，你正在 B 打字。下面的对照使用合成路径和占位会话标识。

```text
使用 CCC 前
  /Users/demo/research  ·  Codex  ·  SID <DEMO-A>
  ❯ 运行本章的检查。
  ■ 429 Too Many Requests
  ❯ 哪个面板停了？刚才的重试送到了吗？

使用 CCC，已授权 A
  A  <DEMO-A>  ❯ 运行本章的检查。
  B  <DEMO-B>  ❯ 补充样本量的说明……
  A  429 → 等待下一次可重试机会 → 向 A 续跑一次
  A  <DEMO-A>  原生记录出现下一轮 → 本章检查输出结果
  B  <DEMO-B>  原草稿仍在输入框里
```

<a id="features"></a>

## 功能

![四项离线续跑测试，均使用合成夹具](assets/features-overview.png)

<sub>画面取自已发布的演示视频（提交 a369955）。这四项测试在 main（979ad79）上未改动，且全部通过。终端由假客户端代替，没有调用模型。</sub>

1. **每次可恢复的失败只续跑一次。** 遇到 429、SSE 空闲超时或其他可重试错误后，CCC 向原 Codex 或 Claude Code 会话发送一次有界续跑，并读取该会话确认回执。第 1 格：确认超时后 agent 开始工作，这次尝试被确认，没有第二次发送。
2. **结果不明的发送不再重发。** 投递状态未知的尝试留在台账里，重启后仍保留。第 2 格：旧错误的回显不会触发任何输入。
3. **不打扰草稿和正在工作的 agent。** CCC 在输入前一刻检查当前轮次和输入框。第 3 格：agent 正在工作或输入框里有草稿时，什么都不发。
4. **暂停优先。** 每次输入前先落盘预留；落盘期间设置的暂停会取消这次发送。第 4 格：零输入，已取消。
5. **Herdr 面板、离线恢复与可选服务。** 独立守卫负责 Herdr 内的 agent 面板，恢复工具按保存的 v3 快照制定计划；网络守卫和批量检查在配置前保持关闭。

<a id="快速开始"></a>
<a id="给编码-agent-的入口"></a>

<a id="start"></a>

## 从你的工作方式开始

**让 Agent 安装操作技能**

> 请从 https://github.com/lzhs1995/ccc 为本客户端安装 CCC 操作技能，运行它的只读检查，告诉我能看到哪些会话。

支持 Agent Skills 的客户端可安装仓库根目录的技能。其他 Agent 可直接读同一份文档。安装服务和授权面板输入各有单独的步骤。 [SKILL.md](SKILL.md) · [AGENTS.md](AGENTS.md) · [Agent 操作指南](docs/agent-guide.md)

**30 秒只读体检**

使用 macOS 13+、Python 3.10+ 和 cmux，另行安装 Codex 或 Claude Code。可选的接入检查需要 Python 3.11+，多 Herdr 守卫使用 Python 3.14。 [cmux](https://cmuxterm.app/)

```sh
git clone https://github.com/lzhs1995/ccc.git
cd ccc
python3 -B cmux_codex_watch.py status
python3 -B bin/cmux-stack status --json
```

已有仓库时直接执行两条 Python 命令。查看守卫模式、状态时间和不可用组件；若 cmux 未连接，先检查连接。

**三种场景，各走三步**

| 任务所在位置 | 1. 找到目标 | 2. 核对身份 | 3. 选择操作 |
| --- | --- | --- | --- |
| cmux | 安装守卫，打开 `ccc tui`。 | 选中目标 Codex surface，按 `a` 登记该终端。 | 用 `ccc status` 核对全部登记，再用 `ccc arm` 启用全局发送。 |
| cmux + Herdr | 安装独立的观察实例。 | 依次运行 `verify`、`once`，核对内层面板和原生会话 ID（SID）。 | 授权目标工作区后，按 Herdr 指南启用输入。 |
| 离线恢复 | 选取含原面板的 v3 快照。 | 在新目录生成预览，读 `plan.json` 核对待确认席位。 | 在独立 Herdr 会话演练，进入具备恢复证据的 CLI 核对原历史。 |

<details>
<summary>展开命令、标识和安装影响</summary>

**cmux.** 安装过程写入本机文件，加载或替换 CCC LaunchAgent，命令别名需要能写入 `/opt/homebrew/bin`。全新安装预设为 dry-run，Claude 续跑关闭。已有安装会沿用原配置。

```sh
python3 cmux_codex_watch.py install
ccc tui
```

用命令行登记时，将 `FULL_SURFACE_UUID` 替换为已核对的完整 UUID。`arm` 解除全局暂停，对所有已登记目标生效。`ccc dry-run` 可恢复观察模式。

```sh
ccc track-surface FULL_SURFACE_UUID
ccc status
ccc arm
```

登记 Claude 还需要 `--allow-non-codex`、`claude_enabled: true` 和有效的原生 Hook 证据。定位 Herdr 内层面板需要额外核对，仅凭外层 cmux surface 无法确定。 [登记与观察](docs/registration-observation.md) · [Codex Hooks](docs/codex-hooks.md) · [运维](docs/operations.md)

**Herdr.** 在仓库根目录为观察实例选一个新目录，安装后运行一轮。这会创建实例文件。原生读取器适用于 Herdr 0.9.5、协议 22。

```sh
instance="$HOME/.ccc-herdr-observe"
python3.14 -B integrations/herdr/manage.py install --instance "$instance"
python3.14 -B integrations/herdr/manage.py verify --instance "$instance"
python3.14 -B integrations/herdr/manage.py once --instance "$instance"
```

指南说明如何为 `--arm` 指定外层守卫实际读取的控制文件，以及回滚前如何停止 `serve`。已有守卫状态由原主控交接。 [Herdr 安装与回滚](docs/herdr.md)

**离线恢复.** 把 `SNAPSHOT` 设为快照路径，`SESSION` 设为保存的会话名，另选一个尚未使用的输出目录。

```sh
python3 -B integrations/herdr-restore/restore.py stage --snapshot "$SNAPSHOT" --session "$SESSION" --out ./preview
python3 -m json.tool ./preview/plan.json
```

`stage` 写出布局和恢复计划。指南说明如何使用 `--auto-enter`、独立服务和客户端，以及如何核验 Codex、Claude、AGY、Grok 的原生历史。 [离线恢复指南](integrations/herdr-restore/README.md)

</details>

## 续跑前的五道检查

1. **授权范围。** 按原主控核对运行模式、暂停状态、排除项和登记范围。
2. **会话身份。** 核对 surface 或内层面板、前台进程和选中的原生会话。Claude 还需核对 Hook 证据。
3. **当前轮次。** 核对当前失败是否可恢复。已有新轮次、正在重连或 Goal 已完成，都会改变判断。
4. **输入框。** 保留未发送草稿和待回答的问题；输入框可安全提交只是发送条件之一。
5. **尝试与收件。** 遵守适用预算和退避时间。收件不明时保留原投递记录，回读原会话再决定下一步。

<a id="核心能力"></a>

<a id="boundaries"></a>

## CCC 能恢复到哪一步

| CCC 能做什么 | 能力边界 |
| --- | --- |
| 为已登记的 Codex、Claude Code 提供有条件的续跑，覆盖支持的 Herdr 面板。 | Gemini、Grok 可以读操作指南；此处未提供它们自己的在线自动续跑适配器。 |
| 识别可重试的传输失败，包括 `idle timeout waiting for SSE` 和 `Encrypted function output content could not be decrypted or decoded.`。 | 供应商仍可能返回 429 或 503。如果上游未提供可读取的期限，确切恢复时间仍未知。 |
| 分别核对发现中断、发起投递、原生收件和任务继续执行的证据。 | 单条投递记录无法证明收件或任务完成。 |
| 根据选定快照和可核验的原生历史，生成离线重建计划。 | 缺少身份凭据的席位会保留待确认。整机重启后的效果取决于已保存状态和各客户端。 |

## 两层终端如何配合

```mermaid
flowchart TD
    W["cmux workspace"] --> S["cmux surface"]
    W --> H["Herdr"]
    H --> P["内层 Agent 面板"]
    S --> G["外层守卫"]
    P --> I["Herdr 守卫"]
    G --> C["核对范围、身份、轮次与草稿"]
    I --> C
    C --> A["按授权投递"]
    A --> R["回读原会话收件记录"]
```

```text
观察与操作
  cmux_codex_watch.py        cmux_supervisor_tui.py
嵌套终端与离线恢复
  integrations/herdr/        integrations/herdr-restore/
供应商限制与网络
  ccc_provider_retry.py      ccc_access_budget.py      ccc_network_guard.py
操作指南与验收
  SKILL.md                   docs/                     tests/          scripts/
```

`ccc tui` 里小写 `a` 登记所选终端，`w` 登记其工作区；小写 `b` 开 50 个空目录槽位，大写 `N` 开 50 个节费短请求槽位，每次最多申请 128 个输出 token。新批次不设累计 HTTP 请求数或运行时长上限，收到一条完整回复后停止新增检查。实际可用并发取决于供应商和网络。 [列含义与快捷键](docs/legacy-reference.md) · [网络守卫](docs/network-guard.md)

<a id="architecture"></a>

## 架构

![CCC 架构：操作命令、watcher、可选服务、Herdr 守卫与离线恢复，以及仓库外的程序](assets/architecture.png)

<sub>带编号的方框都是本仓库 main 979ad79 中的脚本，右侧方框是独立程序。实线箭头表示运行或发送，虚线箭头表示读取。</sub>

**操作命令与状态（1–2）。** `ccc` 子命令和 `ccc tui` 修改配置，TUI 只通过核心 CLI 修改。`bin/cmux-stack status` 以只读方式汇总 watcher、cmux janitor 和 `ccp_new.py` 配置档的状态。

**Watcher（3–7）。** launchd 运行一个 LaunchAgent，即 `cmux_codex_watch.py watch`。它按有界节奏读取每个终端的屏幕、进程和输入框，执行五道检查，最多尝试一次：经 cmux 粘贴一次、回车一次。回执来自 agent 的原生会话。Claude Code 通过非阻塞 hook 上报事件。

**可选服务（8–9）。** 网络守卫探测并切换一个已配置的 Mihomo 选择器，写出 `status.json` 供 watcher 和 TUI 读取。TUI 的 `b` 与 `N` 批次在一个固定工作区里使用 50 个 Codex 标签页，每次检查在发往供应商前先预留。两者在配置前都保持关闭。

**Herdr 守卫与离线恢复（10–11）。** 对 Herdr 内的 agent 面板，守卫在一次 API 提交前一刻重新核对服务器、面板、进程和原生轮次。恢复工具按一个 v3 快照生成计划，只恢复已就绪的席位。

**仓库之外。** launchd、cmux、Codex、Claude Code、Mihomo、模型供应商和 Herdr 都需另行安装、单独运行。

<a id="check"></a>

## 复制五行，检查本机状态

在仓库根目录执行。查漏续时可逐项对照源码版本、支持的参数、守卫状态、已登记目标与各组件状态。

```sh
git rev-parse --short HEAD
python3 -B cmux_codex_watch.py --help
python3 -B cmux_codex_watch.py status
python3 -B cmux_codex_watch.py list
python3 -B bin/cmux-stack status --json
```

<a id="related-projects"></a>

## 相关项目

![相关项目：同作者被打包进来的代码，以及另行安装的依赖 Herdr、cmux 和 Mihomo](assets/related-projects.png)

图 3 记录 [CCC 0.3.5](https://github.com/lzhs1995/ccc/commit/979ad79585216a8cbcb9a1f24cf44034fb27da79) 在 2026-12-09 的项目关系。随附脚本源自 [multi-agent-collaboration 0.4.58](https://github.com/lzhs1995/multi-agent-collaboration/commit/366ac76b6f23b16d3e00900db2c2ea33c1752cf4)。

**图 3 中的 Mihomo。** CCC 调用 Go 代理内核的[控制器接口（Alpha 版本 8800161）](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/hub/route/proxies.go)。该版本与 [v1.19.34 发布版](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.34) 的 LICENSE 文件均收录 GNU GPL v3 条文。GitHub 的 MIT 标签对应默认分支 [main 版本 008b91b](https://github.com/MetaCubeX/mihomo/blob/008b91bfe8c0e2daca0ab69061efd9ea1ad71bd2/README.md)，该版本介绍的是 Python 数据模型。

CCC 不是 GitHub fork，不含 Herdr、cmux 或 Mihomo 的代码。CCC 调用它们的命令行或 socket 接口，三者都需另行安装。Codex 与 Claude Code 是独立产品。

| 项目 | 关系 | CCC 用到的部分 | 区别 | 许可证 | 核对日期 |
| --- | --- | --- | --- | --- | --- |
| [herdrdev/herdr](https://github.com/herdrdev/herdr) | Herdr 守卫的运行依赖；未复制代码 | socket 方法 `session.snapshot`、`pane.read`、`pane.process_info`、`pane.send_input` 和 `agent.prompt` | Herdr 是终端复用器；CCC 判断能否向某个面板安全提交一次续跑。 | Apache-2.0 | 2026-12-09 |
| [manaflow-ai/cmux](https://github.com/manaflow-ai/cmux) | 运行依赖；未复制代码 | CLI 命令 `read-screen`、`send` 和 `send-key` | cmux 是终端应用；CCC 观察它的终端，最多发送一次有界输入。 | 应用与 CLI 为 GPL-3.0-or-later；部分 server 目录为 BUSL-1.1 | 2026-12-09 |
| [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) | 网络守卫的可选依赖；未复制代码 | 对一个已配置选择器调用控制器的 `PUT /proxies/<group>` | Mihomo 是代理内核；CCC 只探测并切换你指定的选择器。 | GNU GPL v3 ([Alpha](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/LICENSE) · [v1.19.34](https://github.com/MetaCubeX/mihomo/blob/0455d0d28c4526937380505153e65a843d8612e8/LICENSE)) | 2026-12-09 |

同作者的代码在两处被打包进来，详见 [NOTICE](NOTICE)：

- `integrations/herdr/runtime/mac/source/` 复制自 [multi-agent-collaboration](https://github.com/lzhs1995/multi-agent-collaboration) 0.4.58（MIT）。106 个文件中 102 个未改、3 个有改动、1 个为新增。
- `integrations/herdr/guard/ccc_original_writer_check.py` 与 [runtime-recovery-kit](https://github.com/lzhs1995/runtime-recovery-kit) 的 `scripts/resume_check.py` 完全相同；该仓库没有许可证文件。

同作者的 [cross-device-remote](https://github.com/lzhs1995/cross-device-remote) 与 [agent-ops-skills-public](https://github.com/lzhs1995/agent-ops-skills-public) 与 CCC 没有共用代码。

## 更新日志

以下摘录部分更新。v0.3.13 和 v0.3.14 的发布日期采用台北时间（UTC+8）。

| 版本 | 改动 | 发布日期 |
| --- | --- | --- |
| [0.3.14](https://github.com/lzhs1995/ccc/releases/tag/v0.3.14) | 在 Herdr 和 cmux 中，本地网关报告上游请求失败并返回 `409` 时，CCC 可继续原来的 Codex 任务。收到 `429` 时，CCC 会按 `Retry-After` 指定的最短时间等待后再试。 | 2026-12-17 |
| [0.3.13](https://github.com/lzhs1995/ccc/releases/tag/v0.3.13) | Antigravity CLI 原地更新后，CCC 仍可识别已有会话，并在 Herdr 或 cmux 中继续执行任务。 | 2026-12-16 |
| [0.3.6](https://github.com/lzhs1995/ccc/releases/tag/v0.3.6) | Codex 原生 `429 Retry-After` SQLite 期限读取、跨标签页单 Codex 前台核验、巡检分阶段计时、池化 Claude 401/403 进展重置退避、`goal_status`/`continued-in` 完工识别与 HFS+ B50 缓存加固。 | 2026-12-13 |
| 0.3.5（已合入） | 支持无错停滞的 Codex 0.164+ Goal 有界退避续跑；Anthropic Safeguards 与停用 key 不可重试熔断；Claude 2.1.303 压缩后与系统排队回合识别（随 `v0.3.6` 统一发版）。 | 2026-12-09 |
| [0.3.4](https://github.com/lzhs1995/ccc/releases/tag/v0.3.4) | Codex 多主 CLI 锁分类、压缩追赶上限与 Claude Safeguards 熔断器。 | 2026-12-01 |
| [0.3.3](https://github.com/lzhs1995/ccc/releases/tag/v0.3.3) | Claude 2.1.303+ `prompt_snapshot` 记账与收件后压缩进展审计。 | 2026-12-01 |
| [0.3.2](https://github.com/lzhs1995/ccc/releases/tag/v0.3.2) | Claude 2.1.303+ 原生证据读取零误挂与视口加固。 | 2026-12-01 |
| [0.3.1](https://github.com/lzhs1995/ccc/releases/tag/v0.3.1) | 预 I/O 孤儿意图清理、已推进回合接管与前向偏移原生收件核验。 | 2026-12-01 |
| [0.3.0](https://github.com/lzhs1995/ccc/releases/tag/v0.3.0) | 三语展示页重构、运维 Skill、TUI 反馈与多 Herdr 套件。 | 2026-12-01 |
| [0.2.29](https://github.com/lzhs1995/ccc/releases/tag/v0.2.29) | AnyRouter 手动线路不可达或 403 时的有界故障转移。 | 2026-09-28 |
| [0.2.28](https://github.com/lzhs1995/ccc/releases/tag/v0.2.28) | N 批首波连接重试与原 50 会话一次性接管恢复。 | 2026-09-27 |
| [0.2.27](https://github.com/lzhs1995/ccc/releases/tag/v0.2.27) | 持续 N 批 50 路重试模式，取消累计次数与总时长截止。 | 2026-09-27 |

完整记录见 [CHANGELOG.md](CHANGELOG.md)（英文）与 [Releases](https://github.com/lzhs1995/ccc/releases)。

## 引用

如果 CCC 对已发表的研究有帮助，请引用：

```text
Lu, R. (2026). CCC (Claude & Codex Continuation Guard) (Version 0.3.18) [Computer software]. https://github.com/lzhs1995/ccc
```

```bibtex
@software{Lu_CCC_Claude_2026,
author = {Lu, Ruipeng},
license = {MIT},
month = dec,
title = {{CCC (Claude \& Codex Continuation Guard)}},
url = {https://github.com/lzhs1995/ccc},
version = {0.3.18},
year = {2026}
}
```

GitHub 仓库侧栏的「Cite this repository」按钮会根据 [CITATION.cff](CITATION.cff) 给出相同的 APA 与 BibTeX 条目。

## Star 历史

[![Star History Chart](https://api.star-history.com/svg?repos=lzhs1995/ccc&type=Date)](https://star-history.com/#lzhs1995/ccc&Date)

<a id="许可协议"></a>

反馈问题时请使用脱敏示例。 [更新记录](CHANGELOG.md) · [已发布版本](https://github.com/lzhs1995/ccc/releases) · [贡献与测试](CONTRIBUTING.md) · [安全说明](SECURITY.md) · [项目视觉资产](docs/branding.md) · [MIT](LICENSE)
