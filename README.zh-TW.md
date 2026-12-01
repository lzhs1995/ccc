<div align="center">

<img src="assets/logo.svg" alt="CCC" width="80">

# CCC

**Codex 或 Claude Code 中斷時，CCC 可以在原終端工作階段接著做，也保住隔壁窗格裡打到一半的草稿。**

[![CI](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/lzhs1995/ccc/actions/workflows/ci.yml)
[![Release v0.3.2](https://img.shields.io/badge/release-v0.3.2-255979)](https://github.com/lzhs1995/ccc/releases/tag/v0.3.2)
[![License MIT](https://img.shields.io/badge/license-MIT-39744b)](LICENSE)
![macOS 13+](https://img.shields.io/badge/macOS-13%2B-555)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-356484)
[![Agent guide for Codex · Claude · Gemini · Grok](https://img.shields.io/badge/agent_guide-Codex_%C2%B7_Claude_%C2%B7_Gemini_%C2%B7_Grok-555)](docs/agent-guide.md)

[English](README.md) · [简体中文](README.zh-CN.md) · [繁體中文](README.zh-TW.md)

[看效果](#example) · [開始使用](#start) · [支援範圍](#boundaries) · [檢查我的環境](#check)

![CCC Workflow Illustration](assets/hero-demo.svg)

<sub>合成離線流程示意圖。圖中的控制台標籤與 8 秒等待用來說明流程。實際 TUI 遇到 429 且沒有伺服器期限紀錄時，會顯示「provider deadline unknown」。</sub>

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

回報問題時請使用去識別化的範例。 [更新紀錄](CHANGELOG.md) · [已發布版本](https://github.com/lzhs1995/ccc/releases) · [貢獻與測試](CONTRIBUTING.md) · [安全說明](SECURITY.md) · [專案視覺素材](docs/branding.md) · [MIT](LICENSE)
