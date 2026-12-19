<div align="center">

<img src="assets/logo.svg" alt="CCC" width="80">

# CCC

**Codex 或 Claude Code 中斷時，CCC 可以在原終端工作階段接著做，也保住隔壁窗格裡打到一半的草稿。**

[![CI](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml)
[![release v0.3.23](https://img.shields.io/badge/release-v0.3.23-255979)](https://github.com/lzhs1995/ccc/releases/tag/v0.3.23)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![macOS 13+](https://img.shields.io/badge/macOS-13%2B-555)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-356484)
[![Agent guide for Codex · Claude · Gemini · Grok](https://img.shields.io/badge/agent_guide-Codex_%C2%B7_Claude_%C2%B7_Gemini_%C2%B7_Grok-555)](docs/agent-guide.md)

[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[看效果](#example) · [開始使用](#start) · [支援範圍](#boundaries) · [檢查我的環境](#check) · [功能](#features) · [架構](#architecture) · [相關專案](#related-projects) · [更新紀錄](#更新紀錄) · [引用](#引用) · [Star 歷史](#star-歷史)

![CCC Workflow Illustration](assets/hero-demo.svg)

<sub>合成離線流程示意圖。圖中的控制台標籤與本地退避用來說明流程。實際 TUI 遇到 429 且沒有伺服器期限紀錄時，會顯示「provider deadline unknown」。</sub>

</div>

<details>
<summary>觀看早期版本的離線示範</summary>

影片用五組合成測試資料，在固定版本的守衛中注入故障，配有繁體中文與英文字幕，無聲。 [概覽 (0:34)](https://youtu.be/_T-k7GqMz0M) · [完整示範 (3:20)](https://youtu.be/PD9xPhSQZvQ)

</details>

<a id="example"></a>

## 10 秒看懂一次續跑

同一工作區裡開著兩個 Codex 窗格。A 受到流量限制，你正在 B 打字。下列對照使用模擬路徑與範例工作階段識別碼。

```text
使用 CCC 前
  /Users/demo/research  ·  Codex  ·  SID <DEMO-A>
  ❯ 執行本章的檢查。
  ■ 429 Too Many Requests
  ❯ 哪個窗格停了？剛才的重試送到了嗎？

使用 CCC，已授權 A
  A  <DEMO-A>  ❯ 執行本章的檢查。
  B  <DEMO-B>  ❯ 補充樣本數的說明……
  A  429 → 等待下次可重試的時機 → 向 A 續跑一次
  A  <DEMO-A>  原生紀錄出現下一輪 → 本章檢查輸出結果
  B  <DEMO-B>  原草稿仍在輸入框裡
```

<a id="features"></a>

## 功能

![四項離線續跑測試，均使用合成測試資料](assets/features-overview.png)

<sub>畫面取自已發布的示範影片（提交 a369955）。這四項測試在 main（979ad79）上未改動，且全部通過。終端由假用戶端代替，沒有呼叫模型。</sub>

1. **每次可復原的失敗只續跑一次。** 遇到 429、SSE 閒置逾時或其他可重試錯誤後，CCC 向原 Codex 或 Claude Code 會話送出一次有界續跑，並讀取該會話確認回執。第 1 格：確認逾時後 agent 開始工作，這次嘗試被確認，沒有第二次送出。
2. **結果不明的送出不再重送。** 投遞狀態未知的嘗試留在帳本裡，重新啟動後仍保留。第 2 格：舊錯誤的回顯不會觸發任何輸入。
3. **不打擾草稿和正在工作的 agent。** CCC 在輸入前一刻檢查目前輪次和輸入框。第 3 格：agent 正在工作或輸入框裡有草稿時，什麼都不送。
4. **暫停優先。** 每次輸入前先寫入預留；寫入期間設定的暫停會取消這次送出。第 4 格：零輸入，已取消。
5. **Herdr 面板、離線復原與選用服務。** 獨立守衛負責 Herdr 內的 agent 面板，復原工具依保存的 v3 快照制定計畫；網路守衛和批次檢查在設定前保持關閉。

<a id="先檢查再操作"></a>
<a id="給各種-coding-agent"></a>

<a id="start"></a>

## 從你的工作方式開始

**請 Agent 安裝操作技能**

> 請從 https://github.com/lzhs1995/ccc 為這個用戶端安裝 CCC 操作技能，執行它的唯讀檢查，告訴我能看到哪些工作階段。

支援 Agent Skills 的用戶端可安裝儲存庫根目錄的技能。其他 Agent 可直接讀同一份文件。安裝服務和授權窗格輸入各有單獨的步驟。 [SKILL.md](SKILL.md) · [AGENTS.md](AGENTS.md) · [Agent 操作指南](docs/agent-guide.md)

**30 秒唯讀檢查**

使用 macOS 13+、Python 3.10+ 和 cmux，另行安裝 Codex 或 Claude Code。選用的存取檢查需要 Python 3.11+，多 Herdr 守衛使用 Python 3.14。 [cmux](https://cmuxterm.app/)

```sh
git clone https://github.com/lzhs1995/ccc.git
cd ccc
python3 -B cmux_codex_watch.py status
python3 -B bin/cmux-stack status --json
```

已有儲存庫時直接執行兩個 Python 指令。查看守衛模式、狀態時間和無法使用的元件；若 cmux 尚未連線，先檢查連線。

<a id="安裝與明確啟用"></a>

**三種情境，各走三步**

| 任務所在位置 | 1. 找到目標 | 2. 核對身分 | 3. 選擇操作 |
| --- | --- | --- | --- |
| cmux | 安裝守衛，開啟 `ccc tui`。 | 選取目標 Codex surface，按 `a` 登記該終端。 | 用 `ccc status` 核對全部登記，再用 `ccc arm` 啟用全域傳送。 |
| cmux + Herdr | 安裝獨立的觀察實例。 | 依序執行 `verify`、`once`，核對內層窗格和原生工作階段識別碼（SID）。 | 授權目標工作區後，依 Herdr 指南啟用輸入。 |
| 離線復原 | 選取含原窗格的 v3 快照。 | 在新目錄產生預覽，讀 `plan.json` 核對待確認的窗格。 | 在獨立 Herdr 工作階段演練，進入具備復原證據的 CLI 核對原始紀錄。 |

<details>
<summary>展開指令、識別碼與安裝影響</summary>

**cmux.** 安裝過程會寫入本機檔案，載入或替換 CCC LaunchAgent，命令別名需要能寫入 `/opt/homebrew/bin`。全新安裝預設為 dry-run，Claude 續跑關閉。既有安裝會沿用原設定。

```sh
python3 cmux_codex_watch.py install
ccc tui
```

從命令列登記時，將 `FULL_SURFACE_UUID` 換成已核對的完整 UUID。`arm` 會解除全域暫停，對所有已登記目標生效。`ccc dry-run` 可恢復觀察模式。

```sh
ccc track-surface FULL_SURFACE_UUID
ccc status
ccc arm
```

登記 Claude 還需要 `--allow-non-codex`、`claude_enabled: true` 和有效的原生 Hook 證據。辨識 Herdr 內層窗格需要額外核對，單憑外層 cmux surface 無法確定。 [登記與觀察](docs/registration-observation.md) · [Codex Hooks](docs/codex-hooks.md) · [維運](docs/operations.md)

**Herdr.** 在儲存庫根目錄為觀察實例選一個新目錄，安裝後執行一輪。這會建立實例檔案。原生讀取器適用於 Herdr 0.9.5、協定 22。

```sh
instance="$HOME/.ccc-herdr-observe"
python3.14 -B integrations/herdr/manage.py install --instance "$instance"
python3.14 -B integrations/herdr/manage.py verify --instance "$instance"
python3.14 -B integrations/herdr/manage.py once --instance "$instance"
```

指南說明如何為 `--arm` 指定外層守衛實際讀取的控制檔，以及還原前如何停止 `serve`。既有守衛狀態由原主控交接。 [Herdr 安裝與還原](docs/herdr.md)

**離線復原.** 把 `SNAPSHOT` 設為快照路徑，`SESSION` 設為儲存的工作階段名稱，另選一個尚未使用的輸出目錄。

```sh
python3 -B integrations/herdr-restore/restore.py stage --snapshot "$SNAPSHOT" --session "$SESSION" --out ./preview
python3 -m json.tool ./preview/plan.json
```

`stage` 寫出配置與復原計畫。指南說明如何使用 `--auto-enter`、獨立伺服器與用戶端，以及如何驗證 Codex、Claude、AGY、Grok 的原生紀錄。 [離線復原指南](integrations/herdr-restore/README.md)

</details>

## 續跑前的五道檢查

1. **授權範圍。** 依原主控核對執行模式、暫停狀態、排除項目與登記範圍。
2. **工作階段身分。** 核對 surface 或內層窗格、前景程序與選取的原生工作階段。Claude 還需核對 Hook 證據。
3. **目前輪次。** 核對目前故障是否可復原。已有新輪次、正在重新連線或 Goal 已完成，都會改變判斷。
4. **輸入框。** 保留未送出的草稿與待回答的問題；輸入框可安全提交只是傳送條件之一。
5. **嘗試與收件。** 遵守適用預算與退避時間。收件狀態不明時保留原投遞紀錄，回讀原工作階段再決定下一步。

<a id="目前提供什麼"></a>

<a id="boundaries"></a>

## CCC 能復原到哪一步

| CCC 能做什麼 | 能力範圍 |
| --- | --- |
| 為已登記的 Codex、Claude Code 有條件地續跑，涵蓋支援的 Herdr 窗格。 | Gemini、Grok 可以讀操作指南；此處未提供它們各自的線上自動續跑介面。 |
| 辨識可重試的傳輸失敗，包括 `idle timeout waiting for SSE` 和 `Encrypted function output content could not be decrypted or decoded.`。 | 供應商仍可能回傳 429 或 503。如果上游未提供可讀取的期限，確切恢復時間仍未知。 |
| 分別核對偵測中斷、發起投遞、原生收件與任務繼續執行的證據。 | 單筆投遞紀錄無法證明收件或任務完成。 |
| 根據選取的快照與可驗證的原生紀錄，產生離線重建計畫。 | 缺少身分憑據的窗格會保留待確認。整機重啟後的效果取決於已儲存的狀態和各用戶端。 |

## 兩層終端如何配合

```mermaid
flowchart TD
    W["cmux workspace"] --> S["cmux surface"]
    W --> H["Herdr"]
    H --> P["內層 Agent 窗格"]
    S --> G["外層守衛"]
    P --> I["Herdr 守衛"]
    G --> C["核對範圍、身分、輪次與草稿"]
    I --> C
    C --> A["依授權投遞"]
    A --> R["回讀原工作階段收件紀錄"]
```

```text
觀察與操作
  cmux_codex_watch.py        cmux_supervisor_tui.py
巢狀終端與離線復原
  integrations/herdr/        integrations/herdr-restore/
供應商限制與網路
  ccc_provider_retry.py      ccc_access_budget.py      ccc_network_guard.py
操作指南與驗收
  SKILL.md                   docs/                     tests/          scripts/
```

`ccc tui` 裡小寫 `a` 登記所選終端，`w` 登記其工作區；小寫 `b` 開 50 個空目錄席位，大寫 `N` 開 50 個節費短請求席位，每次最多要求 128 個輸出 token。新批次不設累計 HTTP 請求數或執行時間上限，收到一筆完整回覆後停止新增檢查。實際可用的同時執行數取決於供應商和網路。 [欄位說明與快捷鍵](docs/legacy-reference.md) · [網路守衛](docs/network-guard.md)

<a id="architecture"></a>

## 架構

![CCC 架構：操作命令、watcher、選用服務、Herdr 守衛與離線復原，以及儲存庫外的程式](assets/architecture.png)

<sub>帶編號的方框都是本儲存庫 main 979ad79 中的腳本，右側方框是獨立程式。實線箭頭表示執行或送出，虛線箭頭表示讀取。</sub>

**操作命令與狀態（1–2）。** `ccc` 子命令和 `ccc tui` 修改設定，TUI 只透過核心 CLI 修改。`bin/cmux-stack status` 以唯讀方式彙整 watcher、cmux janitor 和 `ccp_new.py` 設定檔的狀態。

**Watcher（3–7）。** launchd 執行一個 LaunchAgent，即 `cmux_codex_watch.py watch`。它依有界節奏讀取每個終端的畫面、行程和輸入框，執行五道檢查，最多嘗試一次：經 cmux 貼上一次、按一次 Enter。回執來自 agent 的原生會話。Claude Code 透過非阻塞 hook 回報事件。

**選用服務（8–9）。** 網路守衛探測並切換一個已設定的 Mihomo 選擇器，寫出 `status.json` 供 watcher 和 TUI 讀取。TUI 的 `b` 與 `N` 批次在一個固定工作區裡使用 50 個 Codex 分頁，每次檢查在送往供應商前先預留。兩者在設定前都保持關閉。

**Herdr 守衛與離線復原（10–11）。** 對 Herdr 內的 agent 面板，守衛在一次 API 提交前一刻重新核對伺服器、面板、行程和原生輪次。復原工具依一個 v3 快照產生計畫，只復原已就緒的席位。

**儲存庫之外。** launchd、cmux、Codex、Claude Code、Mihomo、模型供應商和 Herdr 都需另行安裝、單獨執行。

<a id="開發與公開發布"></a>

<a id="check"></a>

## 複製五行，檢查本機狀態

從儲存庫根目錄執行。排查漏續時可逐項對照原始碼版本、支援的參數、守衛狀態、已登記目標與各元件狀態。

```sh
git rev-parse --short HEAD
python3 -B cmux_codex_watch.py --help
python3 -B cmux_codex_watch.py status
python3 -B cmux_codex_watch.py list
python3 -B bin/cmux-stack status --json
```

<a id="related-projects"></a>

## 相關專案

![相關專案：同作者被打包進來的程式碼，以及另行安裝的相依專案 Herdr、cmux 和 Mihomo](assets/related-projects.png)

圖 3 記錄 [CCC 0.3.5](https://github.com/lzhs1995/ccc/commit/979ad79585216a8cbcb9a1f24cf44034fb27da79) 在 2026-12-09 的專案關係。內附腳本源自 [multi-agent-collaboration 0.4.58](https://github.com/lzhs1995/multi-agent-collaboration/commit/366ac76b6f23b16d3e00900db2c2ea33c1752cf4)。

**圖 3 的 Mihomo。** CCC 呼叫 Go 代理核心的[控制器介面（Alpha 版本 8800161）](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/hub/route/proxies.go)。該版本與 [v1.19.34 發布版](https://github.com/MetaCubeX/mihomo/releases/tag/v1.19.34) 的 LICENSE 檔案均收錄 GNU GPL v3 條文。GitHub 的 MIT 標籤對應預設分支 [main 版本 008b91b](https://github.com/MetaCubeX/mihomo/blob/008b91bfe8c0e2daca0ab69061efd9ea1ad71bd2/README.md)，該版本介紹的是 Python 資料模型。

CCC 不是 GitHub fork，不含 Herdr、cmux 或 Mihomo 的程式碼。CCC 呼叫它們的命令列或 socket 介面，三者都需另行安裝。Codex 與 Claude Code 是獨立產品。

| 專案 | 關係 | CCC 用到的部分 | 差異 | 授權 | 核對日期 |
| --- | --- | --- | --- | --- | --- |
| [herdrdev/herdr](https://github.com/herdrdev/herdr) | Herdr 守衛的執行相依；未複製程式碼 | socket 方法 `session.snapshot`、`pane.read`、`pane.process_info`、`pane.send_input` 和 `agent.prompt` | Herdr 是終端多工器；CCC 判斷能否向某個面板安全提交一次續跑。 | Apache-2.0 | 2026-12-09 |
| [manaflow-ai/cmux](https://github.com/manaflow-ai/cmux) | 執行相依；未複製程式碼 | CLI 命令 `read-screen`、`send` 和 `send-key` | cmux 是終端應用程式；CCC 觀察它的終端，最多送出一次有界輸入。 | 應用程式與 CLI 為 GPL-3.0-or-later；部分 server 目錄為 BUSL-1.1 | 2026-12-09 |
| [MetaCubeX/mihomo](https://github.com/MetaCubeX/mihomo) | 網路守衛的選用相依；未複製程式碼 | 對一個已設定選擇器呼叫控制器的 `PUT /proxies/<group>` | Mihomo 是代理核心；CCC 只探測並切換你指定的選擇器。 | GNU GPL v3 ([Alpha](https://github.com/MetaCubeX/mihomo/blob/8800161758a6203680a83c4ed96c96b17e48576a/LICENSE) · [v1.19.34](https://github.com/MetaCubeX/mihomo/blob/0455d0d28c4526937380505153e65a843d8612e8/LICENSE)) | 2026-12-09 |

同作者的程式碼在兩處被打包進來，詳見 [NOTICE](NOTICE)：

- `integrations/herdr/runtime/mac/source/` 複製自 [multi-agent-collaboration](https://github.com/lzhs1995/multi-agent-collaboration) 0.4.58（MIT）。106 個檔案中 102 個未改、3 個有改動、1 個為新增。
- `integrations/herdr/guard/ccc_original_writer_check.py` 與 [runtime-recovery-kit](https://github.com/lzhs1995/runtime-recovery-kit) 的 `scripts/resume_check.py` 完全相同；該儲存庫沒有授權檔案。

同作者的 [cross-device-remote](https://github.com/lzhs1995/cross-device-remote) 與 [agent-ops-skills-public](https://github.com/lzhs1995/agent-ops-skills-public) 與 CCC 沒有共用程式碼。

## 更新紀錄

以下摘錄部分更新。v0.3.13 與 v0.3.14 的發布日期採臺北時間（UTC+8）。

| 版本 | 改動 | 發布日期 |
| --- | --- | --- |
| [0.3.14](https://github.com/lzhs1995/ccc/releases/tag/v0.3.14) | 在 Herdr 和 cmux 中，本機閘道回報上游請求失敗並傳回 `409` 時，CCC 可繼續原來的 Codex 工作。收到 `429` 時，CCC 會依 `Retry-After` 指定的最短時間等候後再試。 | 2026-12-17 |
| [0.3.13](https://github.com/lzhs1995/ccc/releases/tag/v0.3.13) | Antigravity CLI 原地更新後，CCC 仍可辨識既有工作階段，並在 Herdr 或 cmux 中繼續執行任務。 | 2026-12-16 |
| [0.3.6](https://github.com/lzhs1995/ccc/releases/tag/v0.3.6) | Codex 原生 `429 Retry-After` SQLite 期限讀取、跨分頁單 Codex 前景核驗、巡檢分階段計時、池化 Claude 401/403 進展重置退避、`goal_status`/`continued-in` 完工識別與 HFS+ B50 快取加固。 | 2026-12-13 |
| 0.3.5（已併入） | 支援無錯停滯的 Codex 0.164+ Goal 有界退避續跑；Anthropic Safeguards 與停用 key 不可重試熔斷；Claude 2.1.303 壓縮後與系統排隊回合識別（隨 `v0.3.6` 統一發版）。 | 2026-12-09 |
| [0.3.4](https://github.com/lzhs1995/ccc/releases/tag/v0.3.4) | Codex 多主 CLI 鎖分類、壓縮追趕上限與 Claude Safeguards 熔斷器。 | 2026-12-01 |
| [0.3.3](https://github.com/lzhs1995/ccc/releases/tag/v0.3.3) | Claude 2.1.303+ `prompt_snapshot` 記帳與收件後壓縮進展稽核。 | 2026-12-01 |
| [0.3.2](https://github.com/lzhs1995/ccc/releases/tag/v0.3.2) | Claude 2.1.303+ 原生證據讀取零誤掛與視窗加固。 | 2026-12-01 |
| [0.3.1](https://github.com/lzhs1995/ccc/releases/tag/v0.3.1) | 預 I/O 孤兒意圖清理、已推進回合接管與前向偏移原生收件核驗。 | 2026-12-01 |
| [0.3.0](https://github.com/lzhs1995/ccc/releases/tag/v0.3.0) | 三語展示頁重構、維運 Skill、TUI 回饋與多 Herdr 套件。 | 2026-12-01 |
| [0.2.29](https://github.com/lzhs1995/ccc/releases/tag/v0.2.29) | AnyRouter 手動線路不可達或 403 時的有界容錯移轉。 | 2026-09-28 |
| [0.2.28](https://github.com/lzhs1995/ccc/releases/tag/v0.2.28) | N 批首波連線重試與原 50 工作階段一次性接管復原。 | 2026-09-27 |
| [0.2.27](https://github.com/lzhs1995/ccc/releases/tag/v0.2.27) | 持續 N 批 50 路重試模式，取消累計次數與總時長截止。 | 2026-09-27 |

完整紀錄見 [CHANGELOG.md](CHANGELOG.md)（英文）與 [Releases](https://github.com/lzhs1995/ccc/releases)。

## 引用

如果 CCC 對已發表的研究有幫助，請引用：

```text
Lu, R. (2026). CCC (Claude & Codex Continuation Guard) (Version 0.3.23) [Computer software]. https://github.com/lzhs1995/ccc
```

```bibtex
@software{Lu_CCC_Claude_2026,
author = {Lu, Ruipeng},
license = {MIT},
month = dec,
title = {{CCC (Claude \& Codex Continuation Guard)}},
url = {https://github.com/lzhs1995/ccc},
version = {0.3.23},
year = {2026}
}
```

GitHub 儲存庫側欄的「Cite this repository」按鈕會根據 [CITATION.cff](CITATION.cff) 給出相同的 APA 與 BibTeX 條目。

## Star 歷史

[![Star History Chart](https://api.star-history.com/svg?repos=lzhs1995/ccc&type=Date)](https://star-history.com/#lzhs1995/ccc&Date)

回報問題時請使用去識別化的範例。 [更新紀錄](CHANGELOG.md) · [已發布版本](https://github.com/lzhs1995/ccc/releases) · [貢獻與測試](CONTRIBUTING.md) · [安全說明](SECURITY.md) · [專案視覺素材](docs/branding.md) · [MIT](LICENSE)
